# Task: a Rust twin of HiSim's AC-coupled battery, `Battery` on bslib's `ACBatMod`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

A household's AC-coupled battery storage system: an inverter and a battery, modelled by the Python library **bslib
0.7** (`bslib.ACBatMod`), which the component wraps. The energy manager sends it a set point (`LoadingPowerInput`,
W, positive to charge, negative to discharge); bslib caps it at what fills or empties the battery, applies the
converter's minimum power, its stationary deviation and its rated power, computes the conversion losses from a
quadratic loss curve and changes the energy content. The component publishes the AC and DC power, the state of charge,
the charging and discharging power, the largest and smallest power it will take next, the stored energy's increase,
the inverter's and the cells' losses and where those losses go as heat.

It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls `i_save_state()` once, then repeats
`i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all outputs of the whole system stop
changing (often 2–10 passes); only the pass that ends the step counts. So `i_simulate` must be a pure function of
(state saved at the start of the step, inputs of this pass), with the two exceptions below. The battery ignores
`force_convergence`.

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers` (Python's
   `min`/`max` with their tie and NaN rules: `py_min`, `py_max`), `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over (`TwinSpec.handover`)
   and what the battery's adds (`battery_extra`). `/task/handover_example.json` is a real hand-over of this component.
4. **bslib's source, which your twin mirrors**: `/usr/local/lib/python3.11/site-packages/bslib/bslib.py` (installed in
   your container; version 0.7, `pip show bslib`). Read `class ACBatMod` (~line 51 to ~289): `avoid_overcharging`,
   `adjust_to_stationary_deviations`, `get_battery_state`, `charge_battery`, `discharge_battery`, `standby_mode`,
   `change_battery_content`, `simulate`. Not `__init__` (the hand-over carries what it computes), not `DCBatMod`.
5. The Python component, `/workspace/hisim/components/advanced_battery_bslib.py`: in `class Battery` (~line 271)
   `i_save_state`, `i_restore_state`, `i_simulate` (~line 539), `losses_in_watt`, `released_heat_in_watt`,
   `maximum_charging_power_in_watt`; `BslibChargingParameters` (~line 162) and its `recharging_is_blocked`; the state
   record `BatteryState` (~line 941). The rest stays Python: the configuration, `__init__`, `refuse_an_impossible_size`,
   the wiring, and the KPI and cost code.
6. `/workspace/tests/rust_twins/test_battery.py` and `harness.py`: the tests your twin must pass.

## What to build

The crate `/workspace/rust/hisim-battery/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`BatteryTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module
  crate `/workspace/rust/python/hisim-rust-battery/` is already written (one line, `python_twin!`) and builds the
  extension module `hisim_rust_battery` from it.
- One module per Python module the step uses (the guidelines, §2): the component's (`advanced_battery_bslib.rs`) and
  bslib's (`bslib.rs`, mirroring `ACBatMod`'s methods by their names), a `ports.rs` with the component's ports, and unit
  tests for what you port beyond the harness, at least `avoid_overcharging`'s both caps,
  `adjust_to_stationary_deviations`' three branches, `standby_mode`'s two states and `maximum_charging_power_in_watt`.

You may add dependencies to `rust/hisim-battery/Cargo.toml`. Change nothing else under `rust/` but your two crates
(and `Cargo.lock`): not the shared crates, not another twin, not `rust/Cargo.toml`, `rust/clippy.toml` or
`rust/rustfmt.toml`; the gate refuses it. If a shared crate lacks something you need, write it in your crate and say
so in your report. Do not depend on pyo3 or call into Python.

## The hand-over

Besides the common fields, `battery_extra` adds:

- `bslib_parameters`: the numbers `ACBatMod` computes with, as its `__init__` leaves them, keyed by bslib's attribute
  names without the leading underscore: `E_BAT` (usable capacity in **Wh**), `P_AC2BAT_IN`, `P_BAT2AC_OUT` (rated
  powers, W), `ETA_BAT` (0 to 1), `AC2BAT_A_IN`/`_B_IN`/`_C_IN` and `BAT2AC_A_OUT`/`_B_OUT`/`_C_OUT` (the loss
  curves), `SOC_THRESHOLD`, `P_AC2BAT_DEV`, `P_BAT2AC_DEV`, `P_SYS_SOC0_DC`/`_AC`, `P_SYS_SOC1_DC`/`_AC`, `P_PERI_AC`,
  `P_AC2BAT_MIN`, `P_BAT2AC_MIN`, `CORR_FACTOR`. A generic system's custom capacity and inverter power are already
  applied. Read them as given; do not recompute them.
- `bslib_generic`: whether the system is generic (`Manufacturer (PE) == 'Generic'`), which scales the conversion
  losses (below).
- `bslib_recharge_hysteresis_set`: bslib's `_threshold` flag at the hand-over (false).
- `bslib_version`: the bslib release the numbers and equations come from, `"0.7"`. Refuse any other version with a
  `ValueError`: a twin of bslib 0.7's equations must not run another release's.
- `releases_into_heated_zone`: whether the losses go on `HeatToHeatedZoneInWatt` (true) or `HeatLossInWatt`.

The attributes hold `charging_parameters.*` (capacity in Wh, rated and minimum charging power, recharge threshold)
and the state.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order, including bslib's. Known traps:

- **bslib's order in `simulate`**: `p_bs = p_load - P_PERI_AC`; `e_b0 = soc * E_BAT`; `avoid_overcharging`;
  `adjust_to_stationary_deviations`; the rated limit `max(-P_BAT2AC_OUT, min(P_AC2BAT_IN, p_bs))`; the battery state;
  charge, discharge or `0.0`; standby when `p_bat == 0`; the content change; `soc = e_b / E_BAT`; the hysteresis update.
  Keep every formula's operand order (`p_bs * dt / 3600`, `(E_BAT - e_b0) * 3600 / dt`,
  `-((e_b0 * 3600 / dt) * (1 - CORR_FACTOR))`, `e_b0 + p_bat * sqrt(ETA_BAT) * dt / 3600`, `e_b0 + p_bat /
  sqrt(ETA_BAT) * dt / 3600`). `dt` is the step length in s, an int in Python: use it as `f64`.
- **Comparisons and Python's `min`/`max`.** The branches use strict `>` and `<` exactly as written; use the shared
  crate's `py_min`/`py_max` for `min`/`max`, whose result for a tie and for NaN is Python's. The harness drives NaN and
  infinite set points: a NaN set point fails every comparison and ends idle (`adjust_to_stationary_deviations` returns
  `0.0`), an infinite one is capped by `avoid_overcharging`.
- **The conversion losses** (`charge_battery`, `discharge_battery`): `p_bs_norm = p_bs / P_AC2BAT_IN` when charging,
  `abs(p_bs / P_BAT2AC_OUT)` when discharging; the loss is `a * n * n + b * n + c`, multiplied by `(P_AC2BAT_IN /
  1000)` (charging) or `(P_BAT2AC_OUT / 1000)` (discharging) **only for a generic system**; charging returns
  `max(0, p_bs - loss)`, discharging `p_bs - loss`.
- **Python's int zero.** `charge_battery`'s `max(0, x)` and `standby_mode`'s `-max(0, P_SYS_SOC0_DC)` return the
  **int** `0` when `x` (or the consumption) is not above 0; `-0` is still `0`, and it is published as `0.0`, never
  `-0.0`. In Rust `-(0.0_f64)` is `-0.0`, a different bit pattern: reproduce Python's zero. The same holds for the
  component's `charging_power_in_watt = 0` and `discharging_power_in_watt = 0`.
- **The battery state** (`get_battery_state`): charging when `p_bs > 0 and soc < 1 - threshold * (1 - SOC_THRESHOLD)`
  (the bool `threshold` as `0.0` or `1.0`), discharging when `p_bs < 0 and soc > 0`, else neither. Standby: `soc <= 0`
  gives the discharged state's consumptions (`P_SYS_SOC0_*`), any other the charged state's (`P_SYS_SOC1_*`); the AC
  consumption replaces `p_bs`.
- **bslib's hysteresis flag** (`_threshold`) lives in the bslib object, **outside the component's state**: it is set
  after every call as `(threshold and soc > SOC_THRESHOLD) or soc > 1`, and `i_restore_state` does not reset it. Keep it
  in the twin the same way (not in the saved state). The component copies it into `state.recharging_is_blocked` after
  the call; the published maximum uses that state field, bslib's `get_battery_state` its own flag. With the systems
  bslib 0.7 ships the flag is never set (the state of charge never passes 1), so no test can see a mistake here: mirror
  bslib exactly.
- **The state of charge can go below 0.** bslib caps a discharge at 90 % of the content on the AC side, but the cells
  then give the AC power plus the converter's loss, so a nearly empty battery can end a step slightly below 0. The
  component then logs a warning once and sets `negative_soa_warning` to false; nothing restores it. It is a state path
  of the hand-over (`state_paths`): keep it outside the saved state, report it in `get_state`, accept it in
  `set_state`. The log line itself is not part of the twin.
- **The component's step** (`i_simulate`): first the start-of-step maximum (`maximum_charging_power_in_watt` from
  `state.state_of_charge` and `state.recharging_is_blocked`) and the minimum (`charging_parameters.minimum_charging_power_in_watt`);
  then bslib's step; the stored energy's increase `(soc - state.state_of_charge) * capacity_in_watt_hour`; the losses
  (`losses_in_watt`: the stored increase in W is `stored_wh * 3600.0 / dt`); the released heat by location; the
  charging and discharging power from the sign of the AC power. Every one of the 12 outputs is set in every step.
- **The state** is `BatteryState(state_of_charge: float, recharging_is_blocked: bool)`, 0.5 and false before the first
  step; save and restore copy it whole. Use Python's paths (`state.state_of_charge`, `state.recharging_is_blocked`,
  `previous_state.*`) and kinds (`state_types` in the hand-over).

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with a battery in mixed mode whose KPIs match the committed goldens at the same
tolerance. Nothing here needs an approximation: `sqrt` is correctly rounded in both languages, so the twin should be
bit-identical.

The harness's branch coverage of the step code under the `python` case (the component's step methods and every
`ACBatMod` method `simulate` calls) is 98.3 % of the lines and 95.2 % of the branches (40 of 42); the two branches no
case reaches cannot occur in a run (a step length of at most 0 s, and a start-of-step state of charge at or above the
charging limit, which needs the hysteresis flag or a state of charge of at least 1).

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-battery && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_battery-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_battery.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jun_week_900.jsonl.gz --twin hisim_rust_battery --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=battery python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crates made hard, missed or got wrong; and the clippy result.

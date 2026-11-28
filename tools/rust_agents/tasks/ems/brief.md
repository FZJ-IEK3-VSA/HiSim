# Task: a Rust twin of HiSim's energy manager, `L2GenericEnergyManagementSystem`, on the shared twin crate

You are converting one simulation component of HiSim, a household energy simulator, into Rust. The Python
component is the reference and must not change. Your Rust twin computes the component's step; HiSim runs it in place
of the Python step ("mixed mode") and checks that every result is the same, bit for bit.

`/workspace` is the repository, read-only except `/workspace/rust/`. Write nothing anywhere else. The internet is
reachable (crates.io, source code you want to read).

## What the component is

The household's energy manager, an L2 controller. Every pass it adds up the electricity produced (PV, district) and
the consumption it cannot influence, hands the surplus to the ranked participants one by one (residents, heat pump,
battery, car, ...) and sends each a signal, publishes the grid balance and the total consumption, and decides whether
to raise the set temperatures of the building and the water storages to store surplus as heat ("PV mode" with a
space-heating heat pump). It is simulated in timesteps (60 s or 900 s). Every timestep the simulator calls
`i_save_state()` once, then repeats `i_restore_state()` + `i_simulate(timestep, stsv, force_convergence)` until all
outputs of the whole system stop changing (a fixed-point iteration, often 2–10 passes, up to ~30). So `i_simulate`
must be a pure function of (state saved at the start of the step, inputs of this pass, `force_convergence`); only the
pass that ends the step counts. The component reads its inputs and writes its outputs through `stsv`.

The manager's ports are grown by the wiring (it is a dynamic component): which participants it has, their ranks, the
channels its inputs sit on and the dispatch outputs it pairs with them all depend on the system. **The twin never
derives them.** The hand-over carries them by name, already ranked and paired (below).

## What to read first

1. `/workspace/system_docs/rust_coding_style.md`: **how a twin is written**. Follow it: the crate layout, one Rust
   module per Python module with the Python names, the shared crate for everything it offers, the order of
   operations, the lints. `/workspace/system_docs/coding_style.md` is the Python original it builds on.
2. `/workspace/rust/hisim-twin/`: **the shared crate you build on**. Read all of `src/` and its tests: the `Twin`
   trait, `Handover` and `Fields`, `input_ports!`/`output_ports!`, `state_record!` and `Memento`, `numbers`,
   `Refusal`.
3. `/workspace/hisim/rust_engine/twins.py`: the twin contract (module docstring), the hand-over
   (`TwinSpec.handover`) and what the energy manager's adds (`ems_extra`, `ems_wiring`). `/task/handover_example.json`
   is a real hand-over of this component (a heat pump household with a battery).
4. The Python you convert, `/workspace/hisim/components/controller_l2_energy_management_system.py`:
   - `EMSConfig`, `EMSState` and `SurplusAfterParticipants`, `RaiseDecision` (the top of the file);
   - the class constants `SURPLUS_HYSTERESIS_BAND_IN_WATT` and `PV_MODE_MARGIN_IN_WATT`, and the output names;
   - the step: `i_simulate` (~line 1567) and everything it calls: `read_heat_pump_own_need_in_watt`,
     `distribute_available_surplus_electricity_iterative`, `control_electricity_component_iterative`,
     `battery_charging_share_in_watt`, `raise_budget_after_participant_in_watt`, `heat_pump_own_need_in_watt`,
     `decide_raise`, `raises_set_temperatures`, `runs_pv_mode`, `pv_mode_power_target_in_watt`,
     `modify_set_temperatures_for_components_in_case_of_surplus_electricity`; and `i_save_state`, `i_restore_state`.

   The rest stays Python: `__init__` and the default connections, `sort_source_weights_and_components` and the two
   `pair_*` methods (their results are in the hand-over), the KPI and cost code.
5. `/workspace/tests/rust_twins/test_ems.py` and `harness.py`: the tests your twin must pass, with the wirings they
   build.

## The hand-over's extra

Every name is an input or output name of the hand-over's `input_names` / `output_names`.

- `wiring_refusal`: `null`, or the error the Python step raises at timestep 0 because the wiring does not fit (for
  example `"ValueError: EMS: PV mode needs one ranked space-heating heat pump ..."`). Then the twin builds, and its
  `simulate` at timestep 0 refuses with exactly that class and message. The lists below are empty then.
- `ranked_input_names`, `ranked_component_types` (the `ComponentType` enum *names*: `RESIDENTS`, `HEAT_PUMP_BUILDING`,
  `HEAT_PUMP_DHW`, `HEAT_PUMP`, `BATTERY`, `CAR_BATTERY`, `CHP`, `SURPLUS_CONTROLLER_DISTRICT`, `FUEL_CELL`, ... any
  member may appear), `ranked_input_sources` (the component each ranked input reads from) and `ranked_output_names`
  (the dispatch outputs): Python's `inputs_sorted`, `component_types_sorted` and `outputs_sorted`. The step pairs the
  k-th input with the k-th type and the k-th output **by position**; the output list may be longer than the input
  list, and if it is shorter the step refuses (see the traps).
- `production_input_names`, `consumption_uncontrolled_input_names`, `consumption_ems_controlled_input_names`: the
  channels' inputs in the order the step sums them.
- `battery_charging_limit_input_names`: each battery's `maximum` and `minimum` charging-power input, by the battery's
  component name, which is its ranked input's entry in `ranked_input_sources`.
- `heat_pump_information`: `null` without a ranked space-heating heat pump; else the input names `full_load`,
  `minimum_load`, `own_need`, and `hot_water_charge_is_own_need` and `hot_water_draw` (both `null` without a ranked
  hot-water heat pump).
- `dynamic_inputs` and `dynamic_outputs`: how the ports were grown, for the Python stand-in; the twin does not need
  them.
- `config`: the strategy (only `"optimize_own_consumption"` distributes anything) and the three offsets.

## What to build

The crate `/workspace/rust/hisim-ems/` exists with its `Cargo.toml` and no source. Write its `src/`:

- `lib.rs` exporting **`EmsTwin`** at the crate root, a type implementing `hisim_twin::Twin`. The Python module crate
  `/workspace/rust/python/hisim-rust-ems/` is already written (one line, `python_twin!`) and builds the extension
  module `hisim_rust_ems` from it.
- One module per Python module the step uses (the guidelines, §2), a `ports.rs` with the component's fixed ports, and
  unit tests for what you port beyond the harness. The fixed ports are the two static inputs
  (`ElectricityToElectrolyzerUnused`, `ElectricityToBuildingFromDistrict`) and the eight static outputs; every other
  port is resolved by name from the hand-over at construction, once.

You may add dependencies to `rust/hisim-ems/Cargo.toml`. Do not change `rust/hisim-twin`, `rust/hisim-twin-py`,
`rust/Cargo.toml`, `rust/clippy.toml` or `rust/rustfmt.toml`: the gate refuses it. If the shared crate lacks
something you need, write it in your crate and say so in your report. Do not depend on pyo3 or call into Python.

## Getting the same numbers

Reproduce the Python arithmetic operation by operation, in the same order. Known traps in this code:

- **The sums.** `production = sum([...production inputs]) + district` and the two consumption sums use Python's
  `sum`, which starts from the int `0` and adds left to right in the hand-over's order; `available = production -
  uncontrolled`. The total consumption output is `uncontrolled + controlled`.
- **The three tallies.** `distribute_available_surplus_electricity_iterative` follows three numbers through the ranked
  participants: the surplus (grid balance), the surplus after the battery and the raise's budget, each updated per
  participant exactly as the Python does. A battery's charging share is computed twice per battery, first on the
  surplus after the battery, then on the budget, each with that battery's limits read in that pass.
- **The participant step** (`control_electricity_component_iterative`) has a branch per component type: the battery
  and the car are offered the surplus *before* subtracting their draw; the consumers in the list (residents,
  electrolyzer, smart device, every heat pump kind, electric heating, solar thermal) get what is left after their draw
  when there is a surplus (`> 0`), else minus their draw; the CHP adds; the district surplus controller subtracts only
  when there is a surplus, and its `else` leaves the surplus unchanged. A type in no branch (a fuel cell) writes no
  signal and leaves the surplus as it is. An output the step does not write is unset (`None`), not 0.
- **Too few outputs.** If `ranked_output_names` (or the type list) is shorter than `ranked_input_names`, the Python
  step raises a `ValueError` in every pass that distributes; the twin refuses the same.
- **Forced passes hold the decision.** Under `force_convergence` the step still distributes and publishes the grid
  balance, the total and the signals, but it does not decide: it leaves `state` alone and does not write the three
  modifiers or the heat pump's power target (they stay unset). `i_restore_state` does nothing; `i_save_state` copies
  `state` into `previous_state`. The decision reads only `previous_state`.
- **The raise decision.** Without `heat_pump_information` it is `raises_set_temperatures` on the surplus after the
  battery: above the band raise, below minus the band do not, on the band's edges and inside keep the previous
  decision. With it, PV mode (`runs_pv_mode`, a `>=` comparison) and the target (`pv_mode_power_target_in_watt`). The
  hot-water charge counts as own need when its input is `> 0.5`. Use Python's `min` and `max` semantics (first
  argument on a tie, NaN as Python treats it): `numbers::py_min` and `numbers::py_max` in the shared crate.
- **The modifiers.** For every ranked participant in order: a `HEAT_PUMP_BUILDING` writes the building and the
  space-heating storage modifier, a `HEAT_PUMP_DHW` or `HEAT_PUMP` the hot-water storage modifier, the configured
  offset when raised and `0` (published as the float `0.0`) when not. No such participant, no modifier written.
- **The refusals**, with the Python exception's class (`ValueError`) and the same order: the own need is read before
  the distribution, so a negative own need or hot-water draw refuses first; then a negative battery charging limit, at
  that battery; then a minimum load outside `[0, full load]` when PV mode is on and the target is computed.
- **The state.** `EMSState` is a frozen dataclass with one bool, `set_temperatures_are_raised`, under `state.` and
  `previous_state.`; `state_types` in the hand-over gives the kinds. The replay compares every attribute a trace sees
  change, so `get_state` and `set_state` cover both paths with Python's names and kinds.

**What passes:** every case of the harness and every recorded call within relative 1e-9 / absolute 1e-12, and
full-year runs of four golden setups with an energy manager in mixed mode whose KPIs match the committed goldens at
the same tolerance. The step has only additions, subtractions and comparisons: aim for bit-identical.

## How to build and check

```bash
cd /workspace/rust
export CARGO_TARGET_DIR=/tmp/target
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
(cd python/hisim-rust-ems && maturin build --release --out /tmp/wheels)
pip install --user --force-reinstall --no-deps /tmp/wheels/hisim_rust_ems-*.whl
cd /workspace

# the harness, your twin's cases only (without HISIM_TWIN_IMPLEMENTATIONS every case also runs as python and standin)
HISIM_TWIN_IMPLEMENTATIONS=rust HISIM_TWIN_REQUIRED=1 HISIM_TWIN_TRACES=/task/traces \
    python -m pytest -p no:cacheprovider -q -n 8 tests/rust_twins/test_ems.py

# replay a recorded week call by call and see the first calls that disagree
python -m hisim.rust_engine replay /task/traces/hp_jan_week_900.jsonl.gz --twin hisim_rust_ems --rel-tol 0 --abs-tol 0

# a full year of a real household in mixed mode against its golden (about 1 minute)
HISIM_TWINS=ems python scripts/golden_check.py --pairs household_heatpump_building_sizer:full_year_900s \
    --mode yaml --results-root /tmp/golden
```

The harness prints, for a disagreeing case, the step, its inputs and every output that differs. A replay prints the
first disagreeing calls with the recorded and the twin's values. Iterate until all pass and clippy is clean.

## When you are done

Finish with a short report: the crate's modules and which Python module each mirrors; the last results of the checks
above (harness cases passed, replayed calls bit-identical and within tolerance); anything you could not make
identical and why; anything the guidelines or the shared crate made hard, missed or got wrong; and the clippy result.

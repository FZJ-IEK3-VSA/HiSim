# The space-heating buffer: iterated against start-of-step, 2026-10-17

What was measured: the iterated buffer (M2: `MixedNode` with whole-step circuits) and the iterated buffer with
part-load fractions above 600 s (M4, dropped), against the start-of-step buffer of the stage D stack (S, measured on
`stageD-9-close-out`) and against main, on the heat-pump and gas building-sizer twins (and the heat pump sized to
70 %), full year 2021 at 60, 300, 600, 900, 1800 and 3600 s: delivered and booked heat, final energy, comfort, the
buffer's balance and temperature, passes and forced steps, the 100-pass aborts. It led to the two-mode buffer. Cited
by `roadmap/two_mode_buffer_spec.md`, which marks every number it takes from these runs as measured.

## Code

- M2: `origin/sh-buffer-mixed-node` at `38f755ee`, plus `patches/m2_0001_ems_holds_raise_under_forcing.patch` (the
  energy manager holds its set-temperature raise under `force_convergence`; the scratch form of PR #1048, merged as
  `f4cf3166b`) and the window margin, `git cherry-pick 351e4854` (#1010, on `origin/stageD-6-part-load-ports`).
- M3, a diagnostic experiment (distribution and building hold their regime under forcing; it aborts like M2):
  M2 plus `patches/m3_distribution_and_building_hold_regime.patch`.
- M4: M2 plus `patches/m4_fractions_above_600s.patch` (part-load fractions above 600 s, held per step).

## Files

- `scripts/run.py <variant> <energy-system yaml> <simulation yaml> <workdir>`: one run, recording passes and forcing
  per step and the space-heating chain's energies into `<workdir>/result.json` (M4's copy; M2's lacked only the
  fields `steps_gt_100_passes`, `steps_ge_10_passes`, `buffer_mean_T`, `sh_cop_seasonal`, `pass_limit` and a few
  frame columns). `scripts/one.sh` wraps it per twin and step; `scripts/tables.py` writes `m4_tables.md`.
- `full_year_900s.simulation.yaml`: the simulation parameters at 900 s. The other step lengths change only
  `seconds_per_timestep` (60, 300, 600, 1800, 3600); the trace day `day_0522_60s` ran 2021-05-22 to 2021-05-23 at 60 s.
- `m2_years.jsonl`: one result line per M2 year run (the measured passes of the spec's §2.2).
- `m4_tables.md`: M4 against M2 and S, the source of the spec's M4 numbers.

Not kept: the run directories, traces and orchestration scripts, the S and baseline runs and their scripts, and the
notes that compared them; the spec's measured numbers are their record.

## The energy systems

Every twin is the file of `38f755ee`, `energy_systems/household_<twin>.energy_system.yaml`, with these changes:

| twin (file stem) | change against `38f755ee` |
|---|---|
| `heatpump_building_sizer`, `gas_building_sizer` | `data_acquisition_mode: USE_PREDEFINED_PROFILE` (line 23, `USE_LOCAL_LPG` on the base) |
| `heatpump_building_sizer` in M4 | also `- MoreAdvancedHeatPumpHPLib` appended to the inputs of `MoreAdvancedHeatPumpHPLibControllerSH` |
| `heatpump_building_sizer_hp70` | the M4 heat-pump file with `name: household_heatpump_building_sizer_hp70` and `set_thermal_output_power_in_watt: 5450` in the config of `MoreAdvancedHeatPumpHPLib` (about 70 % of the sizer's 7780.75 W) |

## Run again (M2)

```bash
git worktree add WORKTREE 38f755ee
git -C WORKTREE am "$PWD"/roadmap/measurements/2026-10-17-two-mode-buffer/patches/m2_0001_*.patch
git -C WORKTREE cherry-pick 351e4854
mkdir -p WORK_DIR/energy_systems && for t in heatpump gas; do
  git show 38f755ee:energy_systems/household_${t}_building_sizer.energy_system.yaml \
    | sed 's/USE_LOCAL_LPG/USE_PREDEFINED_PROFILE/' > WORK_DIR/energy_systems/household_${t}_building_sizer.energy_system.yaml
done
# copy scripts/ to WORK_DIR/scripts, set the placeholders (README of roadmap/measurements/), then per twin and step:
WORK_DIR/scripts/one.sh M2 WORKTREE heatpump_building_sizer 900 full_year_900s.simulation.yaml
python scripts/tables.py
```

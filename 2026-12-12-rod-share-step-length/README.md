# Case B's rod share against the step length, 2026-12-12

What was measured: whether the midpoint charge target makes the heat pump's backup-rod share, its electricity and the
delivered heat of case B agree between 60 s and 900 s steps, the criterion of the owner's decision of 2026-12-10 in bead
hisim-rod-share-step-length-67f0 (within 1 % for the first January week, within 2 % for the year 2021, and the
floor-heated twin `household_heatpump_building_sizer` not worse than its 1 % calibration of fxix.27). Three
space-heating charge targets above the 600 s part-load threshold were compared at 60, 300, 900 and 3600 s:

- a: today's end target, the heating curve's supply + the energy manager's raise + half the 5 K upper offset (+2.5 K);
- b: an end target at supply + raise (+0 K);
- c: the midpoint rule, which ends a part-load step so that the mean of the buffer's start and end temperatures is the
  target of a, never above the 60 s switch-off point (supply + raise + 5 K); at 60 and 300 s it equals a.

Case B is the recorded `household_heatpump_building_sizer` twin on the unrenovated TABULA row
`DE.N.SFH.02.Gen.ReEx.001.001` (case B of appendix A.2 of `roadmap/emitters_and_room_temperature_spec.md`, 16,270 W
heating load), with radiators pinned to 70/55 °C: the retrofit case, a heat pump on old radiators. All runs use the
shipped predefined occupancy profile.

Result: the midpoint rule fails the criterion (January week +23.11 % rod electricity at 900 s against 60 s, year
+52.14 %; the twin moves from −0.22 % to +3.35 %), so today's target stays. Cited by
`roadmap/heat_pump_model_rework_spec.md` (§5.1 and decision 18), which states the setup and the numbers.

## Base commits

- The measurement: PR #1374 (branch `bead/hisim-rod-share-step-length-67f0`), run on origin/main 8fa917fbb
  (2026-12-11), with the strategy switch in the controller. At that commit radiators are always 70/55 °C, so the rig
  had no pin. The PR's 28 runs (24 of case B, 4 of the twin) ran there; `tables.md` sections 3 and 4 come from them.
- The rerun: origin/main cc93dc8e0 (2026-12-12) with `charge_target_strategy.patch` and the files of this folder.
  #1369 sizes radiators under a heat pump at 55/45 °C since 2026-12-12, so the rig pins case B to 70/55 °C
  (`emitter_design_supply_class: CONVENTIONAL`); with the pin the whole January-week matrix of case B equals the PR's
  figures (`tables.md` section 1). The same commit gives the 55/45 °C line (section 2).

## Files

- `charge_target_strategy.patch`: against cc93dc8e0. Makes the space-heating charge target a Strategy held on the
  controller class (`MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TARGET_TEMPERATURE_STRATEGY`), passing it the
  buffer's start temperature and the part-load flag, and adapts `tests/test_heat_pump_space_heating_part_load.py`.
  The shipped law is unchanged; main never received this switch.
- `case_b_heat_pump.py`: the rig, to be put at `tests/case_b_heat_pump.py`. It builds case B (pinned to 70/55 °C),
  case B with the radiators sized for the heat pump (`case_b_auto_emitters`) and the floor-heated twin, holds the two
  measurement-only laws b and c, and streams every converged step without a result frame.
- `test_case_b_heat_pump.py`: the rig's tests, to be put at `tests/test_case_b_heat_pump.py`.
- `measure_rod_share_step_length.py`: the matrix, to be put at `scripts/measure_rod_share_step_length.py`. It writes
  one `measurement.json` per run and `table.md`, `deviations.md` and (for the whole matrix only) `criterion.md`.
- `tables.md`: the result tables: the January week at 70/55 °C (rerun), the January week at 55/45 °C (rerun), the
  year and the twin (from the PR), and the criterion's figures.

Changed against the PR's files: the 70/55 °C pin and the `case_b_auto_emitters` case; the rig puts the shipped law back
after each run; the script starts as a file, runs two simulations at a time by default (was 28), prints "n/a" for a
missing 60 s run or a zero reference instead of a header-only table or "+0.00 %", and says when it skips
`criterion.md`; one rig test more (a hot-water step) and two extended; docstrings corrected. Not kept: the run directories and JSON files (raw output).
The PR's "hours below 20 °C" column does not reproduce from the rig (it came from another version of it); section 1
carries the rerun's values, and the year table leaves the column out.

## Run again

From a scratch worktree of the base commit, with HiSim installed (`pip install -e .`) and a checkout of this tag at
`RECORD`:

```bash
git apply RECORD/2026-12-12-rod-share-step-length/charge_target_strategy.patch
cp RECORD/2026-12-12-rod-share-step-length/case_b_heat_pump.py tests/
cp RECORD/2026-12-12-rod-share-step-length/test_case_b_heat_pump.py tests/
cp RECORD/2026-12-12-rod-share-step-length/measure_rod_share_step_length.py scripts/
(cd tests && python -m pytest test_case_b_heat_pump.py test_heat_pump_space_heating_part_load.py)

# one case: case B, January week, today's target at 900 s (about 5 s); expect 209.25 kWh rod, 687.67 kWh SH electricity
python scripts/measure_rod_share_step_length.py --out WORK_DIR/rod-share --case case_b --window january_week \
    --rule end_half_offset --step 900
# the January-week matrices of sections 1 and 2 (24 runs, about 2 min with one worker)
python scripts/measure_rod_share_step_length.py --out WORK_DIR/rod-share --workers 1 \
    --case case_b --case case_b_auto_emitters --window january_week
# the whole matrix, years included (40 runs; each 60 s year takes about half an hour and some 450 MB)
python scripts/measure_rod_share_step_length.py --out WORK_DIR/rod-share
```

The script reuses a run's `measurement.json` unless `--force` is given. On a commit after cc93dc8e0 the patch may need
adapting to the controller; the rig's pin keeps case B on 70/55 °C radiators as long as the heat distribution
controller has `emitter_design_supply_class`.

## Obsolescence

No bead beyond the tag's own list (fpqz.3, .4, .5). hisim-rod-share-step-length-67f0, which this record answers, is
closed with the decision; the record stays as long as the tag does.

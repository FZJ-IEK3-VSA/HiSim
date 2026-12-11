# The heat pump's hot-water part-load fraction (hisim-heat-pump-model-rework-fpqz.9), 2026-11-28

What was measured: the gap of the heat pump's hot-water electricity at 900 s and 3600 s against 60 s, before and after
the part-load fraction for the hot-water charge (PR #1299), on `household_heatpump_building_sizer`, its solar-thermal
twin and the stratified prototype's heat-pump twin (`hp_strat_fix60_plr`), full year 2021; plus a bit-identity check of
a January week at 60 s. Result: within 1 % at 900 s with the mixed cylinder (+0.66 %, was +1.02 %; solar twin +0.02 %,
was +0.50 %), not at 3600 s (+6.8 % and +7.0 %) and not with the stratified cylinder (+3.40 % at 900 s), where the
charge-end signal overshoots. Cited by `roadmap/stratified_water_storage_spec.md` §7 as E6 (and D13).

Commits: before = `46543c8e1` (the branch parent, on top of #1293, `WORKTREE_BEFORE`); after = branch
`heat-pump-dhw-part-load` as merged with PR #1299 (`WORKTREE_AFTER`); the stratified runs on `f7405fae0` with the
prototype (`WORKTREE_PLR`).

## The runs

One run is `scripts/run_variant.py <energy_system.yaml> <simulation.yaml> <label>` of
`../2026-11-28-stratified-substep/`, with `PYTHONPATH` set to the worktree. The simulation parameters are that
record's `year_60s`, `year_900s` and `year_3600s` (its `gen_variants.py`); `hp_strat_fix60_plr` is written by its
`make_more_variants.py`.

| label | worktree | energy system |
|---|---|---|
| `before_plain_{60,900,3600}` | before | `energy_systems/household_heatpump_building_sizer.energy_system.yaml` |
| `after_plain_{900,3600}` | after | the same file |
| `after_solar_{900,3600}` | after | `energy_systems/household_heatpump_solar_thermal_building_sizer.energy_system.yaml` |
| `plr_hp_strat_fix60_{60,900,3600}` | PLR | `hp_strat_fix60_plr` |

## Files

- `scripts/measures.py`: the table; `scripts/bitcheck_run.py <energy_system.yaml> <simulation.yaml> <out.pkl>
  <result dir>` and `scripts/bitcompare.py before.pkl after.pkl`: the bit-identity check of every result column.

Not kept: the runs, the queue script.

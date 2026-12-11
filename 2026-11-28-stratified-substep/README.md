# Stratified hot-water cylinder: the sub-stepping prototype, 2026-11-28

What was measured: an uncommitted prototype of the stratified hot-water cylinder (`hisim/components/stratified_dhw_storage/`,
N equal-mass layers, explicit upwind transport) and three rules for its sub-steps, on the Aachen solar-thermal twins
with a heat pump and with a gas boiler, full years, no post-processing. Cited by
`roadmap/stratified_water_storage_spec.md` §7 as E1, E2, E3 and E5; its tables 7.1 and 7.3 to 7.6 hold the numbers.

## Code

- **E1, the prototype**: `prototype.diff` against `230636791` (the commit of `origin/heat-pump-starts-estimate`; it
  adds the cylinder and its test). The Courant rule's failure and fixed 60 s sub-steps against the mixed cylinder,
  N = 5. `substep_demo.py`: the worked step of the spec's §4.3 (the Courant sub-step count of one step in isolation).
- **E2, the upward-only rule**: `upward/upward_rule.diff` on top of the prototype. 300 s sub-steps and the layer
  convergence at N = 5, 10, 20 and 40; the `hp4` layer runs on `f7405fae0` (below).
- **E3, the combined rule**: `combined/combined_rule.diff` on top of the upward-only rule, run on `f7405fae0`, the
  top of the heat-pump stack with the hot-water part-load fraction of PR #1299, with the prototype's files copied in:
  N = 20 on both twins and the six #94 cases.
- **E5, the first timings**: the heat-pump twin mixed against fixed 60 s sub-steps at 60, 900 and 3600 s
  (`scripts/time_variant.py`, one `timing.json` per run).

## The energy systems and parameters

Not kept as files; two generators write all 49 system files and the 12 parameter files this record held, byte for
byte (checked on 2026-12-11):

- `scripts/gen_variants.py` (paths `WORKTREE` = a checkout of `230636791`, `WORK_DIR`): `systems/{gas,hp}_mixed`
  (the twins `household_{gas,heatpump}_solar_thermal_building_sizer` unchanged), `_strat_sub` (the prototype with the
  Courant rule), `_strat_single` (one step), and `params/` (`twoweeks`, `jan`, `jun`, `year` at 60, 900 and 3600 s).
- `scripts/make_more_variants.py <E1 systems> <solar-94 systems> <out>`: the rest, from those and from the six #94
  cases that `../2026-11-28-stratified-solar-94/` translates: `systems/{gas,hp}_strat_fix60` (fixed 60 s sub-steps),
  `hp_strat_fix60_plr` (the heat pump wired into its hot-water controller, the stack of #1299);
  `upward/systems/{gas,hp}_strat_{fix60,fix300,upward}` (`substep_rule` stated) and
  `upward/systems/layers/{hh,hp4}_n{5,10,20,40}`; `combined/systems/<twin or case>_{mixed,fix_n20,comb_n20}`
  (N = 20, `substep_rule` `FIXED_LENGTH` or `COMBINED`); and the three sensitivity variants of the solar-94 record.

## Scripts

- E1: `scripts/run.sh <system> <params> <label>` and `scripts/run_variant.py` (one run: passes per step, wall time,
  the compared columns into `results/<label>/`); `scripts/analyze.py` (totals per run), `scripts/table.py`.
- E2 and E3: `upward/scripts/run_variant_timed.py` and `combined/scripts/run_variant_timed.py` (one run with the
  cylinder's own time; E3's adds per-pass sub-step counters), `upward/scripts/tables.py`,
  `upward/scripts/layer_table.py`, `combined/scripts/tables.py` (the spec's tables).

Run sets: E1, each twin `mixed` and `strat_sub` on `year` at 60, 900 and 3600 s, `strat_fix60` at 900 and 3600 s. E2,
the upward runs as the spec's E2 tables name them (the queue took them as arguments); the layer runs `hh_n<N>` on
`year_900s` and `hp4_n<N>` on the solar-94 record's `year2019_900s`. E3, each twin `comb_n20`, `fix_n20` and mixed
(`hp_mixed_plr`) on `year` at 900 and 3600 s, `comb_n20` also at 60 s; each #94 case `comb_n20`, `fix_n20` and `mixed`
on `year2019_900s`.

Not kept: the per-run columns and pass counts (`results/`), the timings, the logs, the queue scripts, the diagnostic
scripts, the source copies of the prototype and the working reports with E3's tables; the spec's §7 states their
numbers.

## Run again (E1)

```bash
git worktree add WORKTREE 230636791 && git -C WORKTREE apply "$PWD/roadmap/measurements/2026-11-28-stratified-substep/prototype.diff"
# set the paths (README of roadmap/measurements/), then
python scripts/gen_variants.py
scripts/run.sh hp_strat_sub year_900s hp_strat_sub_900 && python scripts/analyze.py hp_strat_sub_900
```

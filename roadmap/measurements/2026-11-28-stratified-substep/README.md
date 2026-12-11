# Stratified hot-water cylinder: the sub-stepping prototype, 2026-11-28

What was measured: an uncommitted prototype of the stratified hot-water cylinder (`hisim/components/stratified_dhw_storage/`,
N equal-mass layers, explicit upwind transport) and three rules for its sub-steps, on the Aachen solar-thermal twins
with a heat pump and with a gas boiler, full years, no post-processing. Cited by
`roadmap/stratified_water_storage_spec.md` §7 as E1, E2, E3 and E5; its tables 7.1 and 7.3 to 7.6 hold the numbers.

## Stages, code and files

- **E1, the prototype** (`prototype.diff` against `230636791`, the commit of `origin/heat-pump-starts-estimate`; it
  adds the cylinder and its test): the Courant rule's failure and fixed 60 s sub-steps against the mixed cylinder,
  N = 5. `systems/` (mixed, stratified with the Courant rule `_sub`, fixed 60 s sub-steps `_fix60`, one step
  `_single`, and `hp_strat_fix60_plr` for the stack with the hot-water part-load fraction), `params/` (January, June,
  two weeks and the year at 60, 900 and 3600 s), `scripts/gen_variants.py` (writes the systems and parameters),
  `scripts/run.sh <system> <params> <label>` and `scripts/run_variant.py` (one run, recording passes per step, wall time
  and the compared columns), `scripts/queue.sh`, `scripts/queue2.sh`, `scripts/analyze.py`, `scripts/table.py`,
  `scripts/mechanisms.py`, `scripts/hp_dhw_detail.py`, `scripts/time_variant.py`; `substep_demo.py`, the Courant
  sub-step count of a step in isolation.
- **E2, the upward-only rule** (`upward/upward_rule.diff` on top of the prototype): 300 s sub-steps and the layer
  convergence at N = 5, 10, 20 and 40. `upward/systems/` (and `upward/systems/layers/` for the convergence),
  `upward/scripts/` (`queue_upward.sh`, `queue_layers.sh`, `run_variant_timed.py`, `tables.py`, `layer_table.py`).
  The layer runs on the stack used `WORKTREE_PLR` (below).
- **E3, the combined rule** (`combined/combined_rule.diff` on top of the upward-only rule), run on `f7405fae0`, the
  top of the heat-pump stack with the hot-water part-load fraction of PR #1299, with the prototype's files copied in:
  N = 20 on both twins and the six #94 cases. `combined/systems/`, `combined/scripts/` (`queue_combined.sh`,
  `run_variant_timed.py`, `tables.py`, `charge_diag.py`), `combined/tables.md` (its tables),
  `combined/charge_diag.txt`.
- **E5, the first timings**: `timing/run_*/timing.json`, the heat-pump twin mixed against fixed 60 s sub-steps at
  60, 900 and 3600 s (`scripts/time_variant.py`).

In the scripts, `WORKTREE` is the checkout the stage ran on (`230636791` with the prototype for E1 and E2,
`f7405fae0` with the prototype and the combined rule for E3) and `WORKTREE_PLR` the `f7405fae0` checkout. Not kept:
the per-run columns and pass counts (`results/`), the logs, the source copies of the prototype and the working
reports; the spec's §7 is their record.

## Run again (E1)

```bash
git worktree add WORKTREE 230636791 && git -C WORKTREE apply "$PWD/roadmap/measurements/2026-11-28-stratified-substep/prototype.diff"
# set the paths (README of roadmap/measurements/), then
scripts/run.sh hp_strat_fix60 year_900s hp_strat_fix60_900 && python scripts/analyze.py
```

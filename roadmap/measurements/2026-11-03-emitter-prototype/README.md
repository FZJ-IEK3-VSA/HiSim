# Emitter prototype campaign of 2026-11-03

What was measured: the EN 442 emitter law, the P-valve variants and the derived heating curve of a throwaway
prototype, on the gas and heat-pump building-sizer twins with the building code replaced per house (02.001 to 12.001),
four emitters (r70o, r70, r55, f35), the first January week and an October week at 60 s and 900 s, and the full year
2021 at 900 s; 646 runs. Cited by `roadmap/emitters_and_room_temperature_spec.md`, Appendix A, which states the
setup, the cases, the variants and every number; they come from `scripts/summary.md`.

Base commit: `d3a1ddc3c` (origin/main, 2026-11-03, `BASE_COMMIT.txt`), with `prototype_emitter.patch` applied.

## Files

- `prototype_emitter.patch`: the prototype against the base commit (not committed anywhere else).
- `inputs/`: the two twins and the simulation parameters of each period and step length.
- `scripts/run_one.sh`: one run, `run_one.sh <house> <gas|hp> <emitter> <jan|oct|year> <dt> <variant> [tag]`; its
  header lists every variant. `scripts/matrix_*.txt`: the argument lists of the run sets, one run per line.
- `scripts/analyse.py` (per-run figures, writes `table_all.csv`), `scripts/decompose.py` (`decompose.csv`, the yearly
  heat above ideal delivery split into the 5R1C loss terms), `scripts/summary.py` (`scripts/summary.md`).
- `scripts/law_check.py`, `scripts/hplib_limits.py`, `scripts/house_table.py`, `scripts/house_conductances.py` with
  their outputs (`*.txt`, `house_conductances.json`): the law's check, hplib's limits and the house table of A.4/A.2.
- `scripts/summary.md`, `decompose.csv`, `scripts/decompose_out.txt`: the result tables.

Not kept: the run directories with their step logs (`runs/`) and the per-run table `table_all.csv` (247 KB), which
`scripts/analyse.py` rebuilds from the runs.

## Run again

```bash
git worktree add WORKTREE d3a1ddc3c && git -C WORKTREE apply "$PWD/roadmap/measurements/2026-11-03-emitter-prototype/prototype_emitter.patch"
# set the paths in scripts/run_one.sh (README of roadmap/measurements/), then, two runs at a time:
xargs -P 2 -L 1 scripts/run_one.sh < scripts/matrix_weeks.txt
python scripts/analyse.py table_all.csv && python scripts/decompose.py decompose.csv && python scripts/summary.py
```

# Emitter prototype campaign of 2026-11-03

What was measured: the EN 442 emitter law, the P-valve variants and the derived heating curve of a throwaway
prototype, on the gas and heat-pump building-sizer twins with the building code replaced per house (02.001 to 12.001),
four emitters (r70o, r70, r55, f35), the first January week and an October week at 60 s and 900 s, and the full year
2021 at 900 s; 646 runs. Cited by `roadmap/emitters_and_room_temperature_spec.md`, Appendix A, which states the
setup, the cases, the variants and every number.

Base commit: `d3a1ddc3c` (origin/main, 2026-11-03), with `prototype_emitter.patch` applied.

## Files

- `prototype_emitter.patch`: the prototype against the base commit (not committed anywhere else).
- `inputs/twins_against_base.diff`: the two twins as they ran, as a diff against the base commit's
  `energy_systems/household_{gas,heatpump}_building_sizer.energy_system.yaml` (the controller reads the energy
  manager; the gas twin states radiators). `inputs/*.simulation.yaml`: the periods and step lengths.
- `scripts/run_one.sh`: one run, `run_one.sh <house> <gas|hp> <emitter> <jan|oct|year> <dt> <variant> [tag]`; its
  header lists every variant. `scripts/matrix_*.txt`: the argument lists of the run sets, one run per line (weeks,
  years, runtime repeats, and the reruns after the prototype's fixes); together the 646 runs.
- `scripts/analyse.py` (per-run figures, writes `table_all.csv`), `scripts/decompose.py` (`decompose.csv`, the yearly
  heat above ideal delivery split into the 5R1C loss terms; it reads `house_conductances.json`, which
  `scripts/house_conductances.py` writes), `scripts/summary.py` (the markdown tables Appendix A quotes).
- `scripts/law_check.py`, `scripts/hplib_limits.py`, `scripts/house_table.py`: the law's check, hplib's limits and
  the house table of A.4 and A.2; they need no run and print what the spec quotes.

Not kept: the run directories with their step logs, the per-run table `table_all.csv`, `decompose.csv` and the
summary tables (the spec's Appendix A states their numbers), and the outputs of the scripts that need no run.

## Run again

```bash
git worktree add WORKTREE d3a1ddc3c && git -C WORKTREE apply "$PWD/roadmap/measurements/2026-11-03-emitter-prototype/prototype_emitter.patch"
mkdir -p WORK_DIR/emitter-runs/inputs && cp roadmap/measurements/2026-11-03-emitter-prototype/inputs/*.simulation.yaml WORK_DIR/emitter-runs/inputs/
git -C WORKTREE archive HEAD energy_systems/household_gas_building_sizer.energy_system.yaml \
    energy_systems/household_heatpump_building_sizer.energy_system.yaml | tar x -C WORK_DIR/emitter-runs
(cd WORK_DIR/emitter-runs && patch -p1 < "$OLDPWD"/roadmap/measurements/2026-11-03-emitter-prototype/inputs/twins_against_base.diff \
    && mv energy_systems/*.yaml inputs/)
# set the paths in scripts/run_one.sh (README of roadmap/measurements/), then, two runs at a time:
xargs -P 2 -L 1 scripts/run_one.sh < scripts/matrix_weeks.txt
python scripts/house_conductances.py
python scripts/analyse.py table_all.csv && python scripts/decompose.py decompose.csv && python scripts/summary.py
```

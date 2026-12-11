# Fluid loops: the dry run of the mass and energy checks, 2026-10-22

What was measured: for one run per recorded energy-system family (January week 2021-01-01 to 2021-01-08 at 900 s,
672 steps, through `run_energy_system`), whether each water loop has one pump owner whose flow the other end reads
(mass check, from the wiring) and whether each device's booked heat matches `m c (T_out − T_in)` of the loop's
published columns within max(1e-6 kWh, 0.1 %) per step (energy check). Cited by `roadmap/fluid_loops_spec.md` §5,
which holds the table.

Base commit: main `635404f30` (with #1117 and #1119).

## Files

- `runs.txt`: the energy-system files run, one per family, with their labels; `w900.simulation.yaml`: the week.
- `scripts/one.sh <energy_system.yaml> <label>`: one run through `scripts/run.py` (counts passes and forced steps).
- `scripts/wiring.py`: builds every energy-system file without running it and dumps the hydronic wiring;
  `scripts/circuits.py` prints every water loop of that dump. Their output for all 44 files plus the mockup and
  `uc1.realized` (the spec's mass column) was not kept: both scripts rebuild it from the base commit without a run.
- `scripts/device_checks.py <run_dir>...`: the per-device energy check; `device_checks.jsonl` its output.

The loop audit of the same day, whose circuit table `device_checks.py` names, was not kept; the check reads the
columns itself.

## Run again

```bash
git worktree add WORKTREE 635404f30
# set the paths in scripts/one.sh (README of roadmap/measurements/), then per line of runs.txt:
scripts/one.sh energy_systems/<file>.energy_system.yaml <label>
python scripts/device_checks.py WORK_DIR/rs/dryrun/runs/* > device_checks.jsonl
```

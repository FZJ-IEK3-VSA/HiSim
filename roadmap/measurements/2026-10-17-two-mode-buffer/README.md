# The space-heating buffer: iterated against start-of-step, 2026-10-17

What was measured: the iterated buffer (M2: `MixedNode` with whole-step circuits) and the iterated buffer with
part-load fractions above 600 s (M4, dropped), against the start-of-step buffer of the stage D stack (S, measured on
`stageD-9-close-out`) and against main, on the heat-pump and gas building-sizer twins (and the heat pump sized to
70 %), full year 2021 at 60, 300, 600, 900, 1800 and 3600 s: delivered and booked heat, final energy, comfort, the
buffer's balance and temperature, passes and forced steps, the 100-pass aborts. It led to the two-mode buffer. Cited
by `roadmap/two_mode_buffer_spec.md`, which marks every number it takes from these runs as measured.

## Code

- M2: `origin/sh-buffer-mixed-node` at `38f755ee`, plus `m2/patches/0001` (the energy manager holds its set-temperature
  raise under `force_convergence`, the code of PR #1048) and `0002` (the window margin, `351e4854`, #1010); `0003` is
  M3, a diagnostic experiment (distribution and building hold their regime under forcing).
- M4: M2 plus `m4/scratch-m4_own_commit.patch` (fractions above 600 s, held per step).

## Files

- `m2/scripts/run.py <variant M|S> <energy-system yaml> <simulation yaml> <workdir>`: one run, recording passes and
  forcing per step and the space-heating chain's energies; `one.sh` and `batch.py` run the sets two at a time;
  `tables.py` writes the tables; `trace_patch.py` and `trace_an.py` trace single steps. `m4/scripts/` the same for M4,
  plus `fractions.py` (how well the held fraction lands the buffer on its target).
- `m2/params/`, `m4/params/`: the periods and step lengths.
- `m2/energy_systems/`, `m4/energy_systems/`: the twins as each set ran them (M4 also the heat pump sized to 70 %);
  `one.sh` reads them as `B/energy_systems/M_household_<twin>.energy_system.yaml`.
- `m2/years.jsonl`: one result line per M2 year run; `m4/tables.md`: the M4 tables against M2 and S.

Not kept: the run directories and traces, the start-of-step (S) and baseline runs and their scripts, and the notes
that compared them; the spec's measured numbers are their record.

## Run again (M2)

```bash
git worktree add WORKTREE 38f755ee && git -C WORKTREE am "$PWD"/roadmap/measurements/2026-10-17-two-mode-buffer/m2/patches/000[12]-*.patch
# set the paths in m2/scripts/one.sh (README of roadmap/measurements/), then per twin and step length:
m2/scripts/one.sh M2 WORKTREE heatpump_building_sizer 900 m2/params/full_year_900s.simulation.yaml
python m2/scripts/tables.py
```

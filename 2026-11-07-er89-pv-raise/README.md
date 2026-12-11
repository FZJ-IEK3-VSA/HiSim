# The energy manager's PV raise within a step (er89), 2026-11-07

What was measured: whether the energy manager's +2 K raise on PV surplus can be kept from undoing its own condition
within a step. Round 1 compared today's decision (option c), a latch at the step's first pass (a) and a hysteresis
band of 200 W to 2 kW on the surplus (b). Round 2 compared options d and e, the raise decided from the heat pump's own
need taken from the step's start; e became decision D10. Heat-pump building-sizer twin with PV, battery and the
P-valve prototype; the 60 week runs of the 709 to 83 comparison (15 house/emitter pairs, January and October weeks,
60 s and 900 s) and three house-years at 900 s (02.002 r70o, 06.003 r70o, 12.001 f35). Cited by
`roadmap/emitters_and_room_temperature_spec.md` (the D10 text in §2, the options in §8 and §9), which gives the
numbers the decision rests on.

Base commit: `d3a1ddc3c` with the emitter prototype and inputs of `../2026-11-03-emitter-prototype/`.

## Files

- `er89_round1_on_emitter.patch`: round 1 on top of `prototype_emitter.patch` (the energy manager's thresholds
  `EMS_HYST_ON_W` / `EMS_HYST_OFF_W`, its per-pass decision log `ems_decisions`, and the PV columns in the step log).
- `er89_round2_on_round1.patch`: round 2 on top of round 1 (switches `EMS_MODE` = `d1`, `d2`, `e`; `EMS_MARGIN_W`,
  `EMS_E_HYST`, `EMS_OWN_FREEZE`).
- `scripts/run_one.sh`, `scripts/run_one_de.sh`: one run of round 1 and round 2 (variants in their headers);
  `scripts/matrix.sh`, `scripts/matrix_de.sh`: the run sets, two at a time (376 and 504 runs).
- `scripts/analyse_er89.py`, `scripts/analyse_de.py`: per-run figures into `table_er89.csv` and `table_er89_de.csv`
  (they import `scripts/analyse.py` of the 2026-11-03 record); `scripts/summary_er89.py`, `scripts/summary_de.py`:
  the tables per variant that the spec's numbers come from.

Not kept: the run directories and step logs, the per-run tables and the summary tables (the spec states the numbers
of the options it compares).

## Run again

```bash
git worktree add WORKTREE d3a1ddc3c
git -C WORKTREE apply "$PWD"/roadmap/measurements/2026-11-03-emitter-prototype/prototype_emitter.patch
git -C WORKTREE apply "$PWD"/roadmap/measurements/2026-11-07-er89-pv-raise/er89_round1_on_emitter.patch
# round 2 only: git -C WORKTREE apply "$PWD"/roadmap/measurements/2026-11-07-er89-pv-raise/er89_round2_on_round1.patch
```

Prepare the inputs as in the 2026-11-03 record's README, set the paths (README of `roadmap/measurements/`) and run
`scripts/matrix.sh` (round 1) or `scripts/matrix_de.sh` (round 2), then the matching analyse and summary scripts.

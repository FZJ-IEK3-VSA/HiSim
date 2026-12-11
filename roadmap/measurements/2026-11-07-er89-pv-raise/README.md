# The energy manager's PV raise within a step (er89), 2026-11-07

What was measured: whether the energy manager's +2 K raise on PV surplus can be kept from undoing its own condition
within a step. Round 1 compared today's decision (option c), a latch at the step's first pass (a) and a hysteresis
band of 200 W to 2 kW on the surplus (b). Round 2 compared options d and e, the raise decided from the heat pump's own
need taken from the step's start; e became decision D10. Heat-pump building-sizer twin with PV, battery and the
P-valve prototype; the 60 week runs of the 709 to 83 comparison (15 house/emitter pairs, January and October weeks,
60 s and 900 s) and three house-years at 900 s (02.002 r70o, 06.003 r70o, 12.001 f35). Cited by
`roadmap/emitters_and_room_temperature_spec.md` (the D10 text in §2), which gives the numbers the decision rests on.

Base commit: `d3a1ddc3c` with the emitter prototype of `../2026-11-03-emitter-prototype/` and its inputs.

## Files

- `prototype_emitter_plus_er89.patch`: the whole round-1 diff against the base commit; `er89_ems_only.patch` its
  energy-manager part (thresholds from `EMS_HYST_ON_W` / `EMS_HYST_OFF_W`, the per-pass decision log).
- `prototype_emitter_plus_er89_de.patch`: the whole round-2 diff; `er89_de_only.patch` the d/e part on top of round 1
  (switches `EMS_MODE` = `d1`, `d2`, `e`; `EMS_MARGIN_W`, `EMS_E_HYST`, `EMS_OWN_FREEZE`).
- `scripts/run_one.sh`, `scripts/run_one_de.sh`: one run (variants in their headers); `scripts/matrix.sh`,
  `scripts/matrix_de.sh`: the run sets, two at a time (376 and 504 runs).
- `scripts/analyse_er89.py`, `scripts/analyse_de.py`: per-run figures (they import the campaign's
  `scripts/analyse.py` of the 2026-11-03 record); `scripts/summary_er89.py`, `scripts/summary_de.py`: the tables.
- `scripts/summary.md` (round 1), `scripts/summary_de.md` (round 2), `table_er89.csv` (round 1, one row per run).

Not kept: the run directories and step logs, and round 2's per-run table `table_er89_de.csv` (236 KB), which
`scripts/analyse_de.py` rebuilds from the runs.

## Run again

Check out `d3a1ddc3c` into `WORKTREE`, apply `prototype_emitter_plus_er89.patch` (round 1) or
`prototype_emitter_plus_er89_de.patch` (round 2), set the paths (README of `roadmap/measurements/`) and run
`scripts/matrix.sh` or `scripts/matrix_de.sh`, then the matching analyse and summary scripts.

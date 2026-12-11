# Emitter spec PR 2: the heat pump's rating point, 2026-12-01

What was measured: RenoVisor full-year runs (2019 Dublin weather, 900 s, KPIs only) of three requests on the mockup's
Irish house, before and after PR 2 of the emitter spec (bead hisim-renovisor-base-emitters-dwm9): `mockup.yaml` (the
vendored mockup: heat pump, low-temperature radiators written as floor heating, external insulation, PV, tank
lagging), `ie_envelope_hp_kept_radiators.yaml` (heat pump and external insulation, no emitter measure) and
`ie_unrenovated_hp_kept_radiators.yaml` (heat pump only). It led to the 52 °C floor on the heat pump's rating flow.
Cited by `roadmap/emitters_and_room_temperature_spec.md` §4.5 and §4.6, which give the numbers.

Commits: before = the branch base `48fe4a23d`; after = the PR's first version (heat pump rated at T_dd, rebased as
`87c92abb2`, `f2ea2b2f7`, `a772a7f3d`); final = the PR as committed (rated at max(T_dd, 52 °C), translator 2.2.0);
after_flow52 = the PR's code with the `state.write` in `translate._flow_temperature` skipped, so the heat pump keeps
the twin's 52 °C rating point.

## Files

- `requests/`: the two requests written for it; `mockup.yaml` is the vendored mockup,
  `hisim/renovisor/contract/calculation-request.mockup-1.yaml` at `48fe4a23d` (copy it into `requests/`).
- `run_set.sh <worktree> <label>`: the three runs of one code version,
  `python -m hisim.renovisor run <request> --out <dir> --period full_year`.
- `scripts/measure.py <runs dir> <label>...`: the before/after table (design temperature, load, T_dd, T_max, rating,
  SCOP, electricity, comfort hours, emitter shortfall, rod share, starts per request and version); it computes T_dd
  and T_max with the PR's `hisim.renovisor.emitters` from each run's realized record.

Not kept: the runs and the printed table; the spec's §4.5 and §4.6 state the numbers they use.

## Run again

Check out each commit into its own worktree, run `run_set.sh <worktree> <label>` for each, then
`PYTHONPATH=<final worktree> python scripts/measure.py <runs dir> before after after_flow52 final`.

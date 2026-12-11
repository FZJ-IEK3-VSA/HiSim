# Matplotlib Sankey: hand layouts, the May 2026 comparison and the automatic layout's first try, 2026-11-08

Three explorations of one day, cited by `roadmap/sankey_matplotlib_layout_spec.md`, which states what each showed and
works their corrections into its design. Each subdirectory holds what it takes to draw its figures again; the runs'
outputs and the figures (PNG, PDF, SVG) were not kept.

## `hand-layouts/`: twelve hand layouts drawn with `matplotlib.sankey`

The twelve building-sizer twins, full year 2021 at 900 s with the energy balance exported
(`full_year_900s_energy_balance.simulation.yaml`), on origin/main `a6654a818` (#1222).

- `draw_sankey.py <run dir> <layout.yaml> <figure stem>`: the prototype renderer; it reads the run's
  `energy_sankey.json`, `balance_report.json`, `all_kpis.json` and `realized.energy_system.yaml`.
- `layouts/`: one hand layout per twin and the shared `_style.yaml`; `layouts/trial/`: the trial with temperatures,
  specific values and plausibility checks; `prototype/`: the two earlier rounds on the heat-pump twin.
- `scripts/run_queue.sh <stem>...`: the runs (keeps the four renderer inputs); `scripts/draw_all.sh`: every figure;
  `scripts/make_trial_layout.py`, `make_pv_variant.py`, `trial_stats.py`, `contact_sheet.py`, `describe.py`: the trial
  layout, the PV variants, the trial's statistics (`trial/trial_stats.json`, with `trial/ranges.yaml` and its
  parameters) and the sheets.

## `may-2026-comparison/`: the heat-pump twin of May 2026 against today

The household heat-pump building-sizer setup at `abf64e662` (2026-05-28, the last origin/main commit before
2026-06-01, run with pandas 2.2.3) against `a6654a818`, both 2021 at 60 s
(`full_year_60s_energy_balance.simulation.yaml`).

- `scripts/run_may2026.py`: the old run and its column summary; `scripts/old_flows.py`: its yearly flows;
  `scripts/build_may2026_sankey.py`: `energy_sankey_may2026.json`, the old run in today's format;
  `scripts/compare.py`: `comparison_table.md`/`.csv` and `mapping_table.md`.
- `draw_sankey_unaccounted.patch`: the change to `../hand-layouts/draw_sankey.py` that draws `unaccounted:` flows grey
  and dashed; `layouts/`: the two layouts.

## `auto-layout-try/`: the automatic layout against every energy-system file

The module `hisim/postprocessing/energy_balance/figure/` on the local branch `sankey-mpl-auto-layout` (62eb94663),
which is not pushed. Every `energy_systems/*.energy_system.yaml` for one week from 2021-01-01 at 900 s
(`one_week_900s_energy_balance.simulation.yaml`), plus the twelve full-year runs of `hand-layouts/`.

- `run_queue.sh <stem>...` (the stems in `stems.txt`): the week runs; `scripts/sweep.py`: lays out and renders every
  run, writing `sweep.json` (faults, overlaps, seconds, growth rounds, connector shapes per run);
  `scripts/contact_sheet.py`: the sheet.
- `v3/`: the third round's sweep (`v3/sweep.json`) and scripts (`convert_layouts.py` turns the hand layouts into pins).
- One figure again: `PYTHONPATH=<worktree> python -m hisim.cli energy-system sankey <run dir> --out <dir>`.

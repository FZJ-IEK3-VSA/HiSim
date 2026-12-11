# The stratified cylinder on RenoVisor's six solar-thermal cases (renovisorissues #94), 2026-11-28

What was measured: whether the stratified hot-water cylinder of the sub-stepping prototype fixes RenoVisor's low
solar-thermal yield. Six RenoVisor cases on the Irish mockup house (heat pump with 4 and 10 m² of collector, gas
boiler with 0, 4, 6 and 10 m²; 250 l), the 2019 Dublin NSRDB weather at 900 s, each with the mixed cylinder and with
the stratified one at N = 5, plus sensitivity runs (N = 10, 300 l, the top 40 % as the backup's zone, 60 s). Cited by
`roadmap/stratified_water_storage_spec.md` §7 as E4; its table 7.2 holds the numbers.

Code: `f7405fae0` (the top of the heat-pump stack, with the hot-water part-load fraction) with the prototype of
`../2026-11-28-stratified-substep/` copied in (fixed sub-steps of at most 60 s).

## Files

- `systems/`: `<case>_mixed` is RenoVisor's translation of the request `st_<case>.json` unchanged
  (`python -m hisim.renovisor translate`); `<case>_strat` swaps the cylinder's class for the prototype and moves the
  collector's inlet sensor and the solar controller to the lower pocket (`scripts/make_variants.py`); the hp4 variants
  are the sensitivity runs.
- `params/`: the 2019 year at 900 s and 60 s, a week at 900 s.
- `scripts/run.sh <system> <params> <label>` and `scripts/run_variant.py`: one run; `scripts/queue.sh`: the set;
  `scripts/analyze.py`, `scripts/table.py`: the table; `scripts/window.py`, `scripts/diag.py`, `scripts/ceiling.py`:
  the weather limit and the diagnostics.
- `req/`: the six requests `st_<case>.json`.

Not kept: the per-run columns and logs, and the translations' mapping reports.

# The stratified cylinder on RenoVisor's six solar-thermal cases (renovisorissues #94), 2026-11-28

What was measured: whether the stratified hot-water cylinder of the sub-stepping prototype fixes RenoVisor's low
solar-thermal yield. Six RenoVisor cases on the Irish mockup house (heat pump with 4 and 10 m² of collector, gas
boiler with 0, 4, 6 and 10 m²; 250 l), the 2019 Dublin NSRDB weather at 900 s, each with the mixed cylinder and with
the stratified one at N = 5, plus sensitivity runs (N = 10, 300 l, the top 40 % as the backup's zone, 60 s). Cited by
`roadmap/stratified_water_storage_spec.md` §7 as E4; its table 7.2 holds the numbers.

Code: `f7405fae0` (the top of the heat-pump stack, with the hot-water part-load fraction) with the prototype of
`../2026-11-28-stratified-substep/` copied in (fixed sub-steps of at most 60 s).

## Files

- `req/`: the six requests `st_<case>.json`.
- `scripts/make_variants.py`: copies each translation to `systems/<case>_mixed` and writes `<case>_strat`, which
  swaps the cylinder's class for the prototype and moves the collector's inlet sensor and the solar controller to the
  lower pocket. The sensitivity variants `hp4_strat_n10`, `hp4_strat_300l` and `hp4_strat_top40` (N = 10; 300 l;
  `primary_coil_outlet_height_as_fraction_of_height: 0.7`) are written by `make_more_variants.py` of the substep
  record. Checked on 2026-12-11: translating the six requests on `f7405fae0`
  (`python -m hisim.renovisor translate req/st_<case>.json --out translated/<case>`) and running both scripts
  reproduces the 15 system files this record held, byte for byte.
- `params/`: the 2019 year at 900 s and 60 s.
- `scripts/run.sh <system> <params> <label>`: one run through the substep record's `scripts/run_variant.py`, with
  `OUT` set to this record's `results/` and `"Weather"` added to `KEEP_COMPONENTS`.
- `scripts/analyze.py`, `scripts/table.py`: the table; `scripts/window.py` (totals over a common window) and
  `scripts/ceiling.py` (the weather-limited ceiling of the collector yield): the weather limit.

The set: every case `mixed` and `strat` on `year2019_900s`, then the sensitivity runs named above.

Not kept: the system files, the per-run columns and logs, the translations' mapping reports, the queue and the
diagnostic script.

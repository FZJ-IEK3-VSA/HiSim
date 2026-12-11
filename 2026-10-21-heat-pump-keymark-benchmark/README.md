# Heat pump COP models against the Keymark certificates, 2026-10-21

What was measured: the error of candidate COP models (hplib's Generic plane with HiSim's two-anchor SCOP
calibration, the Carnot-efficiency law raw, calibrated and solved per unit, the when2heat and Staffell quadratic
fits) at the ten EN 14825 / EN 14511 rating points of 1,743 air/water and 176 brine/water Keymark-certified units;
also the A2 defrost dip, the EN 16147 hot-water COP, the capacity at the bivalent point, and defrost formulations over
German TRY years. Cited by `roadmap/heat_pump_model_rework_spec.md` (§1 and decision 2), which states the numbers
the decisions rest on: air 12.2 % mean error with hplib against 7.7 % with the calibrated Carnot law, brine 10.0 %
against 9.6 %, η 0.451 and d 4.45 K (air), 0.568 and 4.50 K (brine).

Base: origin/main of 2026-10-21, with the hplib model module of that day (`more_advanced_heat_pump_hplib_model`).

## Files

- `keymark_eval/eval_models.py`: scores every model per unit and rating point; `summarize.py` tabulates its output
  into `summary.txt` (the table the spec quotes).
- `keymark_eval/a2_dip.py`, `extra_checks.py`, `roccatello_try.py`, `try_frost.py` with their outputs (`*.txt`): the
  defrost dip at A2, the hot-water and capacity checks, the Roccatello correlation, a fitted frost dip.
- `fork_scripts/defrost_eval.py`, `variant.py`: defrost formulations (EnergyPlus demand and timed defrost, Afjei,
  oemof) over German TRY years; `defrost/defrost_formulations_on_TRY.txt` their output.
- `fork_scripts/quad_vs_keymark.py`: the published closed-form fits, raw; `python/closed_form_fits_vs_keymark.txt`
  its output.

Not kept: the prepared Keymark population `all.json` and the `compare.py` module of hisim-x2mu that `eval_models.py`
imports (`POINTS`, `cop_at`, `heatpump`), so the scripts do not run from this record alone; the raw output
`keymark_eval/results.json` (9.8 MB); the copies of the literature, standards and model sources read for §4 of the
spec, which cites them.

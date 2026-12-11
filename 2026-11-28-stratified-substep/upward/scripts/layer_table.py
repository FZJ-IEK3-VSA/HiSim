"""Layer-count convergence table: totals, solar share and the cylinder's own time per N, and the smallest N within 1 %.

Usage: layer_table.py  (prints Markdown). Reads upward/layers/<case>_n<N>/.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "WORK_DIR/stratified-substep/scripts")
import analyze  # noqa: E402  pylint: disable=wrong-import-position

ROOT = Path("WORK_DIR/stratified-substep/upward/layers")
analyze.RES = ROOT
CASES = {"hp4": "RenoVisor st_hp4 (4 m², heat pump, Dublin 2019, 900 s, wt-strat-substep2)",
         "hh": "household_heatpump_solar_thermal_building_sizer twin (Aachen TRY 2021, 900 s, wt-strat-substep)"}
LAYERS = (5, 10, 20, 40)


def row_values(label):
    """Return the totals, the solar share, the run stats and the timing of one run."""
    r = analyze.totals(label)
    r["solar_share"] = r["collector_heat_kwh"] / (r["collector_heat_kwh"] + r["backup_heat_kwh"])
    import pandas as pd  # pylint: disable=import-outside-toplevel
    frame = pd.read_pickle(ROOT / label / "columns.pkl")
    heat = analyze.col(frame, "DHWStorage", "ThermalPowerFromSecondaryHeatGenerator").clip(lower=0)
    inlet = analyze.col(frame, "DHWStorage", "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius")
    r["collector_inlet_c"] = float((inlet * heat).sum() / heat.sum())
    r["timing"] = json.loads((ROOT / label / "timing.json").read_text())
    r["passes"] = np.load(ROOT / label / "passes.npy")
    return r


for case, title in CASES.items():
    runs = {n: row_values(f"{case}_n{n}") for n in LAYERS if (ROOT / f"{case}_n{n}" / "run_stats.json").exists()}
    if not runs:
        continue
    finest = max(runs)
    f = runs[finest]
    print(f"\n#### {title}\n")
    print(f"% against the finest run, N = {finest}.\n")
    print("| N | collector kWh | backup heat kWh | backup final kWh | standby kWh | unmet kWh | solar share | collector inlet °C | "
          "passes mean / max | loop s | cylinder s (share) | sub-steps per call |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for n, r in runs.items():
        def cell(key, r=r):
            v = r[key]
            return f"{v:.1f}" if n == finest else f"{v:.1f} ({100 * (v / f[key] - 1):+.1f}%)"
        t = r["timing"]
        print(f"| {n} | {cell('collector_heat_kwh')} | {cell('backup_heat_kwh')} | {cell('backup_final_kwh')} | {cell('standby_loss_kwh')} | "
              f"{r['unmet_kwh']:.1f} | {100 * r['solar_share']:.1f}% | {r.get('collector_inlet_c', float('nan')):.1f} | "
              f"{r['mean_passes']:.2f} / {r['max_passes']} | {t['loop_s']:.0f} | {t['cylinder_i_simulate_s']:.1f} "
              f"({100 * t['cylinder_i_simulate_s'] / t['loop_s']:.0f}%) | {t['substeps'] / t['layer_step_calls']:.1f} |")
    for key, name in (("collector_heat_kwh", "collector heat"), ("backup_final_kwh", "backup final energy")):
        within = [n for n, r in runs.items() if abs(r[key] / f[key] - 1) <= 0.01]
        print(f"\nSmallest N within 1 % of N = {finest} on {name}: {min(within) if within else 'none'}")

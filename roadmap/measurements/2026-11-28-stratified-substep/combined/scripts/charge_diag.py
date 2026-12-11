"""Charge diagnostics of the heat-pump/gas twin runs: where the step-length gap in backup heat comes from (N = 20 vs N = 5).

Usage: charge_diag.py root label [label ...]. Per run: mean stored heat, mean upper-pocket temperature, upper pocket at
the end of each charge (last step with backup flow), heat-weighted backup return, collector inlet, backup on-hours.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "WORK_DIR/stratified-solar-94/scripts")
import analyze  # noqa: E402

root = Path(sys.argv[1])
for label in sys.argv[2:]:
    f = pd.read_pickle(root / label / "columns.pkl")
    dt = (f.index[1] - f.index[0]).total_seconds()
    d = "DHWStorage"
    flow = analyze.col(f, d, "WaterMassFlowRateFromHeatGenerator") if any("WaterMassFlowRateFromHeatGenerator" in c for c in f.columns) else None
    backup_w = analyze.col(f, d, "ThermalPowerFromHeatGenerator")
    on = (backup_w > 0).to_numpy()
    upper_end = analyze.col(f, d, "WaterTemperatureAtEndOfStepInCelsius").to_numpy()
    upper_start = analyze.col(f, d, "WaterTemperatureAtStartOfStepInCelsius").to_numpy()
    ends = on & ~np.roll(on, -1)
    starts = on & ~np.roll(on, 1)
    ret = analyze.col(f, d, "StepMeanWaterTemperatureToHeatGeneratorInCelsius")
    stored = analyze.col(f, d, "ThermalEnergyInStorage") / 1000.0
    print(f"{label}: stored mean {stored.mean():.2f} kWh | upper pocket mean {upper_start.mean():.2f} C | charges {int(starts.sum())} | "
          f"upper at charge start {upper_start[starts].mean():.2f} C, at charge end {upper_end[ends].mean():.2f} C | "
          f"backup return (heat-weighted) {(ret * backup_w).sum() / backup_w.sum():.2f} C | backup on-hours {on.sum() * dt / 3600:.0f}")

"""Time-series evidence for the gaps between coarse and fine runs. Usage: mechanisms.py label [label ...]"""
import sys
import numpy as np
import pandas as pd
sys.path.insert(0, "WORK_DIR/stratified-substep/scripts")
from analyze import col, RES


def charges(on):
    """Return (start index, end index exclusive) of each run of True."""
    a = on.to_numpy().astype(int)
    d = np.diff(np.concatenate([[0], a, [0]]))
    return list(zip(np.where(d == 1)[0], np.where(d == -1)[0]))


for label in sys.argv[1:]:
    f = pd.read_pickle(RES / label / "columns.pkl")
    dt = (f.index[1] - f.index[0]).total_seconds()
    d = "DHWStorage"
    upper_end = col(f, d, "WaterTemperatureAtEndOfStepInCelsius")
    upper_start = col(f, d, "WaterTemperatureAtStartOfStepInCelsius")
    tret = col(f, d, "StepMeanWaterTemperatureToHeatGeneratorInCelsius")
    tsup = col(f, d, "WaterTemperatureFromHeatGenerator")
    m = col(f, d, "WaterMassFlowRateToHeatGenerator")
    p = col(f, d, "ThermalPowerFromHeatGenerator")
    on = (m > 0) & (p > 0)
    runs = charges(on)
    end_temps = np.array([upper_end.iloc[e - 1] for s, e in runs])
    start_temps = np.array([upper_start.iloc[s] for s, e in runs])
    durations_h = np.array([(e - s) * dt / 3600 for s, e in runs])
    w = p[on]
    out = {
        "label": label,
        "charges": len(runs),
        "charge_duration_mean_h": durations_h.mean(),
        "upper_pocket_at_charge_start_mean_C": start_temps.mean(),
        "upper_pocket_at_charge_end_mean_C": end_temps.mean(),
        "upper_pocket_at_charge_end_max_C": end_temps.max(),
        "heat_weighted_return_C": float((tret[on] * w).sum() / w.sum()),
        "heat_weighted_supply_C": float((tsup[on] * w).sum() / w.sum()),
        "share_of_backup_heat_with_return_above_55C": float(w[tret[on] > 55].sum() / w.sum()),
    }
    if any(c.startswith("MoreAdvancedHeatPumpHPLib") for c in f.columns):
        hp = "MoreAdvancedHeatPumpHPLib"
        el = col(f, hp, "ElectricalInputPowerDHW")[on]
        out["heat_over_electricity"] = float(w.sum() / el.sum())
    else:
        b = "CondensingGasBoiler"
        gas = col(f, b, "EnergyDemandDhw")[on]
        out["heat_over_gas"] = float((w.sum() * dt / 3600) / gas.sum())
        out["mean_part_load_ratio_in_charge_steps"] = float(col(f, b, "ActualPartLoadRatioDhw")[on].mean())
    lower_start = None
    for c in f.columns:
        if "LowerSensorWaterTemperatureAtStartOfStep" in c:
            lower_start = f[c]
    coll = col(f, d, "ThermalPowerFromSecondaryHeatGenerator")
    cm = col(f, d, "WaterMassFlowRateToSecondaryHeatGenerator")
    con = cm > 0
    out["collector_pump_hours"] = float(con.sum() * dt / 3600)
    out["collector_heat_weighted_return_C"] = float((col(f, d, "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius")[con] * coll[con]).sum() / coll[con].sum())
    tapw = col(f, d, "ThermalPowerConsumptionDHW")
    out["tap_heat_drawn_during_backup_charge_share"] = float(tapw[on].sum() / tapw.sum())
    print({k: (round(v, 3) if isinstance(v, float) else v) for k, v in out.items()})

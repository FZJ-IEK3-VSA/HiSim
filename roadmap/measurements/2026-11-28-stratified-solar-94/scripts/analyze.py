"""Totals and diagnostics per run from results/<label>/columns.pkl. Usage: analyze.py label [label ...] (JSON lines)."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

RES = Path("WORK_DIR/stratified-solar-94/results")


def col(frame, component, field):
    """Return the column of a component's field."""
    matches = [c for c in frame.columns if c.startswith(f"{component} - {field} [")]
    if len(matches) != 1:
        raise KeyError(f"{component} {field}: {matches}")
    return frame[matches[0]]


def has(frame, component):
    """Return whether the frame holds columns of the component."""
    return any(c.startswith(f"{component} - ") for c in frame.columns)


def totals(label):
    """Return the totals and diagnostics of one run, energies in kWh."""
    frame = pd.read_pickle(RES / label / "columns.pkl")
    stats = json.loads((RES / label / "run_stats.json").read_text())
    dt_s = (frame.index[1] - frame.index[0]).total_seconds()
    kwh = dt_s / 3600.0 / 1000.0
    d = "DHWStorage"
    backup_w = col(frame, d, "ThermalPowerFromHeatGenerator")
    collector_w = col(frame, d, "ThermalPowerFromSecondaryHeatGenerator")
    tap_w = col(frame, d, "ThermalPowerConsumptionDHW")
    loss_w = col(frame, d, "HeatToHeatedZoneInWatt") + col(frame, d, "HeatLossInWatt")
    stored_wh = col(frame, d, "ThermalEnergyIncreaseInStorage")
    residual_wh = (backup_w + collector_w - tap_w - loss_w) * dt_s / 3600.0 - stored_wh
    out = {
        "label": label,
        "dt_s": dt_s,
        "collector_heat_kwh": collector_w.sum() * kwh,
        "backup_heat_kwh": backup_w.sum() * kwh,
        "tap_heat_kwh": tap_w.sum() * kwh,
        "unmet_kwh": col(frame, d, "ThermalEnergyUnmetDHWInWattHour").sum() / 1000.0,
        "standby_loss_kwh": loss_w.sum() * kwh,
        "stored_change_kwh": stored_wh.sum() / 1000.0,
        "balance_residual_kwh": residual_wh.sum() / 1000.0,
        "balance_residual_max_abs_wh": float(residual_wh.abs().max()),
        "mean_passes": stats["mean_passes"],
        "max_passes": stats["max_passes"],
        "loop_wall_time_s": stats["loop_wall_time_s"],
    }
    total_heat = out["collector_heat_kwh"] + out["backup_heat_kwh"]
    out["solar_share"] = out["collector_heat_kwh"] / total_heat if total_heat else 0.0
    if has(frame, "MoreAdvancedHeatPumpHPLib"):
        hp = "MoreAdvancedHeatPumpHPLib"
        dhw_mode = col(frame, hp, "OnOffStateHeatpump") == 2
        out["backup_type"] = "heat pump"
        out["backup_final_kwh"] = (col(frame, hp, "ElectricalInputPowerDHW") + col(frame, hp, "ElectricalInputPowerHeatingRod").where(dhw_mode, 0.0)).sum() * kwh
        out["backup_return_heat_weighted_degc"] = float((col(frame, hp, "TemperatureInputDHW") * backup_w).sum() / backup_w.sum())
    else:
        b = "CondensingGasBoiler"
        out["backup_type"] = "gas"
        out["backup_final_kwh"] = col(frame, b, "EnergyDemandDhw").sum() / 1000.0
        out["backup_return_heat_weighted_degc"] = float((col(frame, d, "StepMeanWaterTemperatureToHeatGeneratorInCelsius") * backup_w).sum() / backup_w.sum())
    # Backup heat by season and time of day.
    months = frame.index.month
    hours = frame.index.hour
    summer = (months >= 5) & (months <= 8)
    out["backup_heat_may_to_aug_kwh"] = backup_w[summer].sum() * kwh
    out["backup_heat_may_to_aug_00_to_12_kwh"] = backup_w[summer & (hours < 12)].sum() * kwh
    out["backup_heat_may_to_aug_12_to_24_kwh"] = backup_w[summer & (hours >= 12)].sum() * kwh
    monthly_c = collector_w.groupby(months).sum() * kwh
    monthly_b = backup_w.groupby(months).sum() * kwh
    out["monthly_solar_share"] = [round(float(c / (c + b)), 3) if (c + b) else 0.0 for c, b in zip(monthly_c, monthly_b)]
    out["monthly_collector_kwh"] = [round(float(c), 1) for c in monthly_c]
    out["monthly_backup_kwh"] = [round(float(b), 1) for b in monthly_b]
    if has(frame, "SolarThermalSystem"):
        s = "SolarThermalSystem"
        inlet = col(frame, d, "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius")
        out["collector_side_heat_kwh"] = col(frame, s, "ThermalPowerOutput").sum() * kwh
        out["collector_pump_electricity_kwh"] = col(frame, s, "ElectricityConsumptionOutput").sum() * kwh
        out["collector_inlet_heat_weighted_degc"] = float((inlet * collector_w).sum() / collector_w.sum()) if collector_w.sum() else float("nan")
        sun_w = col(frame, s, "SolarPowerOnCollector")
        out["solar_on_collector_kwh"] = sun_w.sum() * kwh
        out["collector_efficiency"] = out["collector_heat_kwh"] / out["solar_on_collector_kwh"]
        out["collector_heat_loss_kwh"] = col(frame, s, "CollectorHeatLoss").sum() * kwh
        running = collector_w > 0
        out["collector_running_hours"] = float(running.sum() * dt_s / 3600.0)
        # Sun on the collector while the pump stands still: lost yield candidates, split by why.
        top = col(frame, d, "WaterTemperatureAtStartOfStepInCelsius")
        if has_layers := any("Layer5" in c for c in frame.columns):
            top = col(frame, d, "WaterTemperatureOfLayer5AtStartOfStepInCelsius")
        lower = col(frame, d, "LowerSensorWaterTemperatureAtStartOfStepInCelsius") if has_layers else col(frame, d, "WaterTemperatureAtStartOfStepInCelsius")
        idle_sun = (~running) & (sun_w > 0)
        out["sun_on_collector_while_idle_kwh"] = sun_w[idle_sun].sum() * kwh
        hot_cap = lower >= 75.0
        out["sun_on_collector_idle_lower_pocket_ge_75degc_kwh"] = sun_w[idle_sun & hot_cap].sum() * kwh
        out["steps_lower_pocket_ge_75degc_share"] = float(hot_cap.mean())
        out["collector_heat_by_inlet_band_kwh"] = {
            band: float(collector_w[(inlet >= lo) & (inlet < hi)].sum() * kwh)
            for band, lo, hi in (("<30", -99, 30), ("30-45", 30, 45), ("45-55", 45, 55), ("55-65", 55, 65), (">=65", 65, 999))
        }
        # Morning backup charge on sunny days: backup heat before 12:00 on days the collector delivered > 2 kWh.
        day = frame.index.normalize()
        coll_day = collector_w.groupby(day).sum() * kwh
        sunny_days = coll_day[coll_day > 2.0].index
        sunny = day.isin(sunny_days)
        out["sunny_days_collector_gt_2kwh"] = int(len(sunny_days))
        out["backup_heat_on_sunny_days_kwh"] = backup_w[sunny].sum() * kwh
        out["backup_heat_on_sunny_days_before_12_kwh"] = backup_w[sunny & (hours < 12)].sum() * kwh
        out["mean_top_degc"] = float(top.mean())
        out["mean_lower_pocket_degc"] = float(lower.mean())
    if any("NumberOfSubsteps" in c for c in frame.columns):
        out["max_substeps"] = int(col(frame, d, "NumberOfSubsteps").max())
        out["internal_residual_max_abs_wh"] = float(col(frame, d, "TankBalanceResidualInWattHour").abs().max())
    return out


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in totals(name).items()}))

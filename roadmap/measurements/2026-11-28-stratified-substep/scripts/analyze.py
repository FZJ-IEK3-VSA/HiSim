"""Totals per run from results/<label>/columns.pkl and run_stats.json. Usage: analyze.py label [label ...] (prints JSON lines)."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

RES = Path("WORK_DIR/stratified-substep/results")


def col(frame, component, field):
    """Return the column of a component's field."""
    matches = [c for c in frame.columns if c.startswith(f"{component} - {field} [")]
    if len(matches) != 1:
        raise KeyError(f"{component} {field}: {matches}")
    return frame[matches[0]]


def totals(label):
    """Return the comparison totals of one run, energies in kWh."""
    frame = pd.read_pickle(RES / label / "columns.pkl")
    stats = json.loads((RES / label / "run_stats.json").read_text())
    dt = (frame.index[1] - frame.index[0]).total_seconds()
    kwh = dt / 3600.0 / 1000.0
    d = "DHWStorage"
    coil1 = col(frame, d, "ThermalPowerFromHeatGenerator")
    coil2 = col(frame, d, "ThermalPowerFromSecondaryHeatGenerator")
    tap = col(frame, d, "ThermalPowerConsumptionDHW")
    loss = col(frame, d, "HeatToHeatedZoneInWatt") + col(frame, d, "HeatLossInWatt")
    stored_wh = col(frame, d, "ThermalEnergyIncreaseInStorage")
    residual_wh = (coil1 + coil2 - tap - loss) * dt / 3600.0 - stored_wh
    out = {
        "label": label,
        "dt_s": dt,
        "collector_heat_kwh": coil2.sum() * kwh,
        "backup_heat_kwh": coil1.sum() * kwh,
        "tap_heat_kwh": tap.sum() * kwh,
        "unmet_kwh": col(frame, d, "ThermalEnergyUnmetDHWInWattHour").sum() / 1000.0,
        "standby_loss_kwh": loss.sum() * kwh,
        "stored_change_kwh": stored_wh.sum() / 1000.0,
        "residual_abs_sum_kwh": residual_wh.abs().sum() / 1000.0,
        "residual_max_abs_wh": residual_wh.abs().max(),
        "mean_passes": stats["mean_passes"],
        "max_passes": stats["max_passes"],
        "loop_wall_time_s": stats["loop_wall_time_s"],
        "wall_time_s": stats["wall_time_s"],
    }
    if any(c.startswith("MoreAdvancedHeatPumpHPLib") for c in frame.columns):
        hp = "MoreAdvancedHeatPumpHPLib"
        dhw_mode = col(frame, hp, "OnOffStateHeatpump") == 2
        out["backup_final_kwh"] = (col(frame, hp, "ElectricalInputPowerDHW") + col(frame, hp, "ElectricalInputPowerHeatingRod").where(dhw_mode, 0.0)).sum() * kwh
        out["generator_side_heat_kwh"] = col(frame, hp, "ThermalOutputPowerDHW").sum() * kwh
        out["backup_on_hours"] = dhw_mode.sum() * dt / 3600.0
    else:
        b = "CondensingGasBoiler"
        out["backup_final_kwh"] = col(frame, b, "EnergyDemandDhw").sum() / 1000.0
        out["generator_side_heat_kwh"] = col(frame, b, "ThermalOutputPowerDhw").sum() * kwh
        out["backup_on_hours"] = (col(frame, b, "ActualPartLoadRatioDhw") * (col(frame, b, "WaterOutputMassFlowDhw") > 0)).sum() * dt / 3600.0
    out["collector_side_heat_kwh"] = col(frame, "SolarThermalSystem", "ThermalPowerOutput").sum() * kwh
    if any("NumberOfSubsteps" in c for c in frame.columns):
        n = col(frame, d, "NumberOfSubsteps")
        out["max_substeps"] = int(n.max())
        out["steps_with_substeps_gt_1"] = int((n > 1).sum())
        out["max_courant"] = float(col(frame, d, "LargestCourantNumberOfStep").max())
        out["internal_residual_max_abs_wh"] = float(col(frame, d, "TankBalanceResidualInWattHour").abs().max())
    return out


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(json.dumps({k: (round(v, 4) if isinstance(v, float) else v) for k, v in totals(name).items()}))

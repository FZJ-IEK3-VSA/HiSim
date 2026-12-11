"""Compute the trial's statistics from the run's all_results.csv, all_kpis.json and realized energy system.

Usage: python trial_stats.py <result dir> <out json>

Loop temperatures are flow-weighted over the steps a loop carries water: mean = sum(m*T)/sum(m) (the heat
capacity c is constant and cancels), maximum supply = 99th percentile of the supply temperature weighted by the
mass flow. The loop columns are the ones the energy balance resolves (balance_report.json, `loop`).
"""
import json
import sys

import numpy as np
import pandas as pd
import yaml

result, out = sys.argv[1], sys.argv[2]
STEP_H = 0.25
frame = pd.read_csv(f"{result}/all_results.csv", index_col=0)
columns = {c.split(" [")[0]: c for c in frame.columns}


def col(component_output: str) -> np.ndarray:
    """One result column, by 'Component.Output' as the balance report names it."""
    component, output = component_output.split(".", 1)
    return frame[columns[f"{component} - {output}"]].to_numpy(dtype=float)


def weighted_percentile(values, weights, q):
    order = np.argsort(values)
    v, w = values[order], weights[order]
    cum = np.cumsum(w) / w.sum()
    return float(np.interp(q / 100, cum, v))


balance = json.load(open(f"{result}/balance_report.json"))
loops = {}
for component in balance["components"]:
    for port in component.get("ports", []):
        if port.get("loop"):
            loops[port["loop"]["mass_flow"]] = port["loop"]
names = {"MoreAdvancedHeatPumpHPLib.MassFlowOutputSH": "heat pump → buffer",
         "HeatDistributionSystem.WaterMassFlowHDS": "buffer → heat distribution",
         "MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW": "heat pump → hot-water tank coil"}
realized = yaml.safe_load(open(f"{result}/realized.energy_system.yaml"))["components"]
emitter = realized["HeatDistributionSystem"]["config"]["heating_system"]
EMITTER_SUPPLY_LIMIT = {"FLOORHEATING": 35.0, "LOW_TEMPERATURE_RADIATOR": 55.0, "RADIATOR": 70.0}[emitter]  # EmitterDesign.for_type
stats = {"loops": {}}
for mass, loop in loops.items():
    m = col(loop["mass_flow"])
    supply, ret = col(loop["supply_temperature"]), col(loop["return_temperature"])
    on = m > 1e-9
    entry = {"name": names.get(mass, mass), "columns": loop, "steps_with_flow": int(on.sum()), "hours_with_flow": float(on.sum() * STEP_H),
             "supply_mean_flow_weighted_c": float((m[on] * supply[on]).sum() / m[on].sum()),
             "return_mean_flow_weighted_c": float((m[on] * ret[on]).sum() / m[on].sum()),
             "supply_p99_flow_weighted_c": weighted_percentile(supply[on], m[on], 99),
             "supply_mean_plain_time_average_c": float(supply.mean())}
    if mass == "HeatDistributionSystem.WaterMassFlowHDS":
        entry["design_supply_limit_c"] = EMITTER_SUPPLY_LIMIT
        entry["design_limit_source"] = f"EmitterDesign.for_type({emitter})"
        entry["hours_above_limit"] = float(((supply > EMITTER_SUPPLY_LIMIT) & on).sum() * STEP_H)
    stats["loops"][mass] = entry

tank = col("DHWStorage.WaterTemperatureAtEndOfStepInCelsius")
stats["tank"] = {"hours_below_40_c": float((tank < 40).sum() * STEP_H), "hours_at_or_above_60_c": float((tank >= 60).sum() * STEP_H),
                 "min_c": float(tank.min()), "max_c": float(tank.max()), "column": "DHWStorage.WaterTemperatureAtEndOfStepInCelsius"}
buffer = col("SimpleHotWaterStorage.WaterMeanTemperatureInStorage")
stats["buffer"] = {"min_c": float(buffer.min()), "max_c": float(buffer.max()), "column": "SimpleHotWaterStorage.WaterMeanTemperatureInStorage"}

hp_heat = col("MoreAdvancedHeatPumpHPLib.ThermalOutputPowerTotalHeatpump")
outside = col("Weather.TemperatureOutside")
rated_w = float(realized["MoreAdvancedHeatPumpHPLib"]["config"]["set_thermal_output_power_in_watt"])
days = np.arange(len(frame)) // 96  # 96 steps of 900 s per day, from 2021-01-01
day_series = pd.Series(outside).groupby(np.asarray(days)).mean()
coldest = day_series.idxmin()
on_coldest = np.asarray(days) == coldest
stats["heat_pump"] = {"runtime_hours": float((hp_heat > 1).sum() * STEP_H), "rated_thermal_power_kw": rated_w / 1000,
                      "full_load_hours": float(hp_heat.sum() * STEP_H / rated_w), "max_thermal_power_kw": float(hp_heat.max() / 1000),
                      "max_thermal_power_on_coldest_day_kw": float(hp_heat[on_coldest].max() / 1000), "coldest_day": str((pd.Timestamp("2021-01-01") + pd.Timedelta(days=int(coldest))).date()),
                      "coldest_day_mean_outside_c": float(day_series.min()),
                      "starts_from_counter": float(col("MoreAdvancedHeatPumpHPLib.CounterOnOff").max())}
soc = col("Battery.StateOfCharge")
stats["battery"] = {"mean_state_of_charge": float(soc.mean()),
                    "capacity_kwh": float(realized["Battery"]["config"]["custom_battery_capacity_generic_in_kilowatt_hour"])}
stats["pv"] = {"peak_power_kw": float(realized["PVSystem"]["config"]["power_in_watt"]) / 1000}
stats["building"] = {"building_code": realized["Building"]["config"]["building_code"]}
stats["household"] = {"profile": realized["UTSPConnector"]["config"].get("name_of_predefined_loadprofile")}
json.dump(stats, open(out, "w"), indent=1, default=str)
print(json.dumps(stats, indent=1, default=str))

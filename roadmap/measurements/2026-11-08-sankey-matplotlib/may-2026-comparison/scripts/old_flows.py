"""Integrate the May 2026 run's result columns to the yearly flows of today's Sankey (kWh); writes old_flows.json."""
import json
import sys
import numpy as np
import pandas as pd

RUN = "WORK_DIR/sankey-may2026/runs/may2026"
df = pd.read_pickle(f"{RUN}/results_full.pkl.gz")
H = 60 / 3600.0  # hours per 60 s step


def col(name):
    hits = [c for c in df.columns if c.startswith(name + " [")]
    assert len(hits) == 1, (name, hits)
    return df[hits[0]].to_numpy(dtype=float)


def kwh_w(name, part="all"):
    v = col(name)
    if part == "pos":
        v = np.clip(v, 0, None)
    elif part == "neg":
        v = np.clip(v, None, 0)
    return float(v.sum() * H / 1000)


def kwh_wh(name, part="all"):
    v = col(name)
    if part == "pos":
        v = np.clip(v, 0, None)
    elif part == "neg":
        v = np.clip(v, None, 0)
    return float(v.sum() / 1000)


f = {}
f["pv_ac_pos"] = kwh_w("PVSystem - ElectricityOutput", "pos")
f["pv_ac_neg"] = kwh_w("PVSystem - ElectricityOutput", "neg")
f["grid_import"] = kwh_w("ElectricityMeter - ElectricityFromGridInWatt")
f["grid_export"] = kwh_w("ElectricityMeter - ElectricityToGridInWatt")
f["household_el"] = kwh_w("UTSPConnector - ElectricalPowerConsumption")
f["hp_el_sh"] = kwh_w("MoreAdvancedHeatPumpHPLib - ElectricalInputPowerSH")
f["hp_el_dhw"] = kwh_w("MoreAdvancedHeatPumpHPLib - ElectricalInputPowerDHW")
f["hp_el_total"] = kwh_w("MoreAdvancedHeatPumpHPLib - ElectricalInputPowerTotalHeatpump")
f["hp_el_cooling"] = kwh_w("MoreAdvancedHeatPumpHPLib - ElectricalInputPowerForCooling")
f["ambient"] = kwh_w("MoreAdvancedHeatPumpHPLib - ThermalPowerInputFromEnvironment")
f["hp_th_sh"] = kwh_w("MoreAdvancedHeatPumpHPLib - ThermalOutputPowerSH")
f["hp_th_sh_neg"] = kwh_w("MoreAdvancedHeatPumpHPLib - ThermalOutputPowerSH", "neg")
f["hp_th_dhw"] = kwh_w("MoreAdvancedHeatPumpHPLib - ThermalOutputPowerDHW")
f["hp_th_total"] = kwh_w("MoreAdvancedHeatPumpHPLib - ThermalOutputPowerTotalHeatpump")
f["buf_from_hp"] = kwh_w("SimpleHotWaterStorage - ThermalPowerFromHeatGenerator")
f["buf_to_hds"] = kwh_w("SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution")
f["buf_to_hds_pos"] = kwh_w("SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution", "pos")
f["buf_to_hds_neg"] = kwh_w("SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution", "neg")
f["buf_from_hds_wh"] = kwh_wh("SimpleHotWaterStorage - ThermalEnergyFromHeatDistribution")
f["buf_standby"] = kwh_w("SimpleHotWaterStorage - StandbyHeatLoss")
f["buf_increase"] = kwh_wh("SimpleHotWaterStorage - ThermalEnergyIncreaseInStorage")
e = col("SimpleHotWaterStorage - ThermalEnergyInStorage")
f["buf_energy_end_minus_start"] = float((e[-1] - e[0]) / 1000)
f["hds_delivered"] = kwh_w("HeatDistributionSystem - ThermalPowerDelivered")
f["dhw_from_hp"] = kwh_w("DHWStorage - ThermalPowerFromHeatGenerator")
f["dhw_taps"] = kwh_w("DHWStorage - ThermalPowerConsumptionDHW")
f["dhw_taps_wh"] = -kwh_wh("DHWStorage - ThermalEnergyConsumptionDHW")
f["dhw_standby"] = kwh_w("DHWStorage - StandbyHeatLoss")
f["dhw_increase"] = kwh_wh("DHWStorage - ThermalEnergyIncreaseInStorage")
e = col("DHWStorage - ThermalEnergyInStorage")
f["dhw_energy_end_minus_start"] = float((e[-1] - e[0]) / 1000)
f["solar_gains"] = kwh_w("Building - SolarGainThroughWindows")
f["internal_gains"] = kwh_w("Building - InternalHeatGainsFromOccupancy")
f["residents_heat"] = kwh_w("UTSPConnector - HeatingByResidents")
f["devices_heat"] = kwh_w("UTSPConnector - HeatingByDevices")
f["total_to_residence"] = kwh_w("Building - TotalThermalPowerToResidence")
f["theoretical_heating"] = kwh_w("Building - TheoreticalHeatingDemand")
tm = col("Building - TemperatureMeanThermalMass")
f["thermal_mass_T_start"] = float(tm[0])
f["thermal_mass_T_end"] = float(tm[-1])
f["battery_charge_ac"] = kwh_w("Battery - ChargingPower")
f["battery_discharge_ac"] = -kwh_w("Battery - DischargingPower")
ac = col("Battery - AcBatteryPowerUsed")
dc = col("Battery - DcBatteryPowerUsed")
f["battery_ac_pos"] = float(np.clip(ac, 0, None).sum() * H / 1000)
f["battery_ac_neg"] = float(-np.clip(ac, None, 0).sum() * H / 1000)
f["battery_dc_pos"] = float(np.clip(dc, 0, None).sum() * H / 1000)
f["battery_dc_neg"] = float(-np.clip(dc, None, 0).sum() * H / 1000)
soc = col("Battery - StateOfCharge")
f["battery_soc_start"] = float(soc[0])
f["battery_soc_end"] = float(soc[-1])
f["battery_soc_mean"] = float(soc.mean())
f["ems_total_consumption"] = kwh_w("L2EMSElectricityController - TotalElectricityConsumption")
ti = col("Building - TemperatureIndoorAir")
f["indoor_air_min"] = float(ti.min())
f["indoor_air_max"] = float(ti.max())
f["indoor_air_kh_below_19"] = float(np.clip(19 - ti, 0, None).sum() * H)
f["indoor_air_kh_below_20"] = float(np.clip(20 - ti, 0, None).sum() * H)
dhw_t = col("DHWStorage - WaterMeanTemperatureInStorage")
f["dhw_tank_T_min"] = float(dhw_t.min())
f["dhw_tank_hours_below_40"] = float((dhw_t < 40).sum() * H)
cop = col("MoreAdvancedHeatPumpHPLib - COP")
json.dump(f, open(f"{RUN}/old_flows.json", "w"), indent=1)
for k, v in f.items():
    print(f"{k:32s} {v:12.2f}")
if len(sys.argv) > 1:
    print([c for c in df.columns])

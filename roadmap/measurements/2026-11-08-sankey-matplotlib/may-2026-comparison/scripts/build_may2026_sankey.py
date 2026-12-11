"""Build energy_sankey_may2026.json (the 'overall' view in the format draw_sankey.py reads) from the May 2026 run.

Inputs: runs/may2026/old_flows.json (yearly integrals of the old result columns, scripts/old_flows.py) and the
old run's configuration (battery capacity, PV peak power, building thermal capacitance). Every link carries the
same label as today's energy balance, so the same layout grammar applies. Flows the old version did not output
are NOT links: the layout draws them as residuals (gaps) of the component's drawn flows.
Writes runs/may2026_sankey/{energy_sankey.json, balance_report.json, all_kpis.json, realized.energy_system.yaml}
and ../energy_sankey_may2026.json.
"""
import json
import os
import shutil

BASE = "WORK_DIR/sankey-may2026"
f = json.load(open(f"{BASE}/runs/may2026/old_flows.json"))
OUT = f"{BASE}/runs/may2026_sankey"
os.makedirs(OUT, exist_ok=True)

BATTERY_CAPACITY_KWH = 22.27          # scenario.json: custom_battery_capacity_generic_in_kilowatt_hour
PV_POWER_W = 22272.28                 # scenario.json: PVSystem power_in_watt
C_M_KWH_PER_K = 19998000.0 / 3.6e6    # BuildingInformation.thermal_capacity_of_building_thermal_mass (old code), 5.555 kWh/K

nodes = []


def node(name, kind):
    for i, n in enumerate(nodes):
        if n["name"] == name:
            return i
    nodes.append({"name": name, "kind": kind})
    return len(nodes) - 1


links = []


def link(src, src_kind, dst, dst_kind, value, carrier, kind, label, source_of_value):
    links.append({"source": node(src, src_kind), "target": node(dst, dst_kind), "value_kwh": value, "carrier": carrier,
                  "kind": kind, "label": label, "may2026_source": source_of_value})


def loss(comp, port, value, carrier, src):
    link(comp, "component", f"{comp} · {port}", "loss", value, carrier, "loss", f"{comp}.{port}", src)
    link(f"{comp} · {port}", "loss", "outdoors", "boundary", value, carrier, "loss", f"{comp}.{port}", src)


def stored(comp, port, change_kwh, carrier, src):
    """Positive change = energy stored (component -> store); negative = released (store -> component)."""
    if change_kwh >= 0:
        link(comp, "component", f"{comp} · stored", "storage", change_kwh, carrier, "storage", f"{comp}.{port}", src)
    else:
        link(f"{comp} · stored", "storage", comp, "component", -change_kwh, carrier, "storage", f"{comp}.{port}", src)


# Building
link("sun", "boundary", "Building", "component", f["solar_gains"], "solar", "boundary", "Building.SolarGainThroughWindows",
     "Building - SolarGainThroughWindows [W], integrated")
building_store = C_M_KWH_PER_K * (f["thermal_mass_T_end"] - f["thermal_mass_T_start"])
stored("Building", "ThermalMassStoredEnergyIncreaseInWattHour", building_store, "room_heat",
       "derived: C_m (5.555 kWh/K, old BuildingInformation) x (last - first Building - TemperatureMeanThermalMass)")
link("HeatDistributionSystem", "component", "Building", "component", f["hds_delivered"], "space_heating_heat", "transfer",
     "Building.HeatReceivedInWatt", "HeatDistributionSystem - ThermalPowerDelivered [W], integrated (the building's input)")
link("UTSPConnector", "component", "Building", "component", f["residents_heat"], "room_heat", "transfer", "Building.HeatingByResidents",
     "UTSPConnector - HeatingByResidents [W], integrated")
link("UTSPConnector", "component", "Building", "component", f["devices_heat"], "room_heat", "transfer", "Building.HeatingByDevices",
     "UTSPConnector - HeatingByDevices [W], integrated")
# Household
link("ElectricityMeter", "meter", "UTSPConnector", "component", f["household_el"], "electricity", "metered",
     "UTSPConnector.ElectricalPowerConsumption", "UTSPConnector - ElectricalPowerConsumption [W], integrated")
link("residents' body heat", "boundary", "UTSPConnector", "component", f["residents_heat"], "room_heat", "boundary",
     "UTSPConnector.BodyHeatToBuildingInWatt", "same series as UTSPConnector - HeatingByResidents (May 2026 had no separate body-heat port)")
# PV and meter
link("PVSystem", "component", "ElectricityMeter", "meter", f["pv_ac_pos"] + f["pv_ac_neg"], "electricity", "metered",
     "PVSystem.ElectricityOutput", "PVSystem - ElectricityOutput [W], integrated, signed (26,328.5 kWh day output minus 10.1 kWh night draw)")
link("grid import", "boundary", "ElectricityMeter", "meter", f["grid_import"], "electricity", "meter_boundary",
     "ElectricityMeter.ElectricityFromGridInWatt", "ElectricityMeter - ElectricityFromGridInWatt [W], integrated")
link("ElectricityMeter", "meter", "grid export", "boundary", f["grid_export"], "electricity", "meter_boundary",
     "ElectricityMeter.ElectricityToGridInWatt", "ElectricityMeter - ElectricityToGridInWatt [W], integrated")
# Heat pump
link("ElectricityMeter", "meter", "MoreAdvancedHeatPumpHPLib", "component", f["hp_el_sh"], "electricity", "metered",
     "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH", "MoreAdvancedHeatPumpHPLib - ElectricalInputPowerSH [W], integrated")
link("ElectricityMeter", "meter", "MoreAdvancedHeatPumpHPLib", "component", f["hp_el_dhw"], "electricity", "metered",
     "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW", "MoreAdvancedHeatPumpHPLib - ElectricalInputPowerDHW [W], integrated")
link("ambient heat source", "boundary", "MoreAdvancedHeatPumpHPLib", "component", f["ambient"], "ambient_heat", "boundary",
     "MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment", "MoreAdvancedHeatPumpHPLib - ThermalPowerInputFromEnvironment [W], integrated")
link("MoreAdvancedHeatPumpHPLib", "component", "SimpleHotWaterStorage", "component", f["buf_from_hp"], "space_heating_heat", "transfer",
     "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH",
     "receiving end: SimpleHotWaterStorage - ThermalPowerFromHeatGenerator [W], integrated (the heat pump's ThermalOutputPowerSH says 13,194.4 kWh)")
link("MoreAdvancedHeatPumpHPLib", "component", "DHWStorage", "component", f["dhw_from_hp"], "domestic_hot_water_heat", "transfer",
     "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW",
     "receiving end: DHWStorage - ThermalPowerFromHeatGenerator [W], integrated (the heat pump's ThermalOutputPowerDHW says 4,239.4 kWh)")
# Buffer
stored("SimpleHotWaterStorage", "ThermalEnergyIncreaseInStorage", f["buf_energy_end_minus_start"], "space_heating_heat",
       "SimpleHotWaterStorage - ThermalEnergyInStorage [Wh], last minus first value")
loss("SimpleHotWaterStorage", "StandbyHeatLoss", f["buf_standby"], "space_heating_heat", "SimpleHotWaterStorage - StandbyHeatLoss [W], integrated")
link("SimpleHotWaterStorage", "component", "HeatDistributionSystem", "component", f["buf_to_hds"], "space_heating_heat", "transfer",
     "HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS",
     "sending end: SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution [W], integrated, signed (12,454.6 out, 31.0 back)")
# Hot-water tank
stored("DHWStorage", "ThermalEnergyIncreaseInStorage", f["dhw_energy_end_minus_start"], "domestic_hot_water_heat",
       "DHWStorage - ThermalEnergyInStorage [Wh], last minus first value")
loss("DHWStorage", "StandbyHeatLoss", f["dhw_standby"], "domestic_hot_water_heat", "DHWStorage - StandbyHeatLoss [W], integrated")
link("DHWStorage", "component", "hot water drawn at the taps", "boundary", f["dhw_taps"], "domestic_hot_water_heat", "boundary",
     "DHWStorage.ThermalPowerConsumptionDHW", "DHWStorage - ThermalPowerConsumptionDHW [W], integrated")
# Battery
link("ElectricityMeter", "meter", "Battery", "component", f["battery_charge_ac"], "electricity", "metered", "Battery.ChargingPower",
     "Battery - ChargingPower [W], integrated")
link("Battery", "component", "ElectricityMeter", "meter", f["battery_discharge_ac"], "electricity", "metered", "Battery.DischargingPower",
     "Battery - DischargingPower [W], integrated (sign flipped)")
battery_store = BATTERY_CAPACITY_KWH * (f["battery_soc_end"] - f["battery_soc_start"])
stored("Battery", "StoredEnergyIncreaseInWattHour", battery_store, "electricity",
       "derived: 22.27 kWh x (last - first Battery - StateOfCharge)")
inverter = (f["battery_ac_pos"] - f["battery_dc_pos"]) + (f["battery_dc_neg"] - f["battery_ac_neg"])
loss("Battery", "InverterLossInWatt", inverter, "electricity",
     "derived: sum(AcBatteryPowerUsed - DcBatteryPowerUsed) while charging + sum(|Dc| - |Ac|) while discharging")
cell = f["battery_dc_pos"] - f["battery_dc_neg"] - battery_store
loss("Battery", "CellLossInWatt", cell, "electricity", "derived: DC energy in - DC energy out - stored change")

view = {"nodes": nodes, "links": links}
doc = {"_note": "Hand-mapped from the May 2026 run (abf64e662, 2026-05-28): HiSim had no energy balance then. "
                "Links use today's labels; flows the old version did not output are absent and drawn as residuals by the layout. "
                "Each link's may2026_source names the column(s) it was integrated from.",
       "overall": view}
json.dump(doc, open(f"{OUT}/energy_sankey.json", "w"), indent=1)
shutil.copy(f"{OUT}/energy_sankey.json", f"{BASE}/energy_sankey_may2026.json")

classes = {"Building": "Building", "UTSPConnector": "UtspLpgConnector", "PVSystem": "PVSystem", "MoreAdvancedHeatPumpHPLib": "MoreAdvancedHeatPumpHPLib",
           "SimpleHotWaterStorage": "SimpleHotWaterStorage", "DHWStorage": "SimpleDHWStorage", "HeatDistributionSystem": "HeatDistribution",
           "Battery": "Battery"}
json.dump({"verdict": "none (May 2026 had no energy balance)",
           "components": [{"component": k, "class": v} for k, v in classes.items()], "undeclared": []},
          open(f"{OUT}/balance_report.json", "w"), indent=1)
shutil.copy(f"{BASE}/runs/may2026/all_kpis.json", f"{OUT}/all_kpis.json")
with open(f"{OUT}/realized.energy_system.yaml", "w") as h:
    h.write(f"# not a realized file: May 2026 had none; only what the drawing reads\ncomponents:\n  PVSystem:\n    config:\n      power_in_watt: {PV_POWER_W}\n")

# per-component residuals (in - out - stored), for the layout and the README
bal = {}
for l in links:
    for end, sign in (("target", 1), ("source", -1)):
        n = nodes[l[end]]
        if n["kind"] in ("component", "meter"):
            bal.setdefault(n["name"], 0.0)
            bal[n["name"]] += sign * l["value_kwh"]
for k, v in bal.items():
    print(f"{k:28s} in - out = {v:10.2f} kWh")
print("building stored", building_store, "battery stored", battery_store, "inverter", inverter, "cell", cell)

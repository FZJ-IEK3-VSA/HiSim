"""Write comparison_table.md/.csv (May 2026 vs today, 60 s, 2021) and mapping_table.md."""
import csv
import json

BASE = "WORK_DIR/sankey-may2026"
old = json.load(open(f"{BASE}/energy_sankey_may2026.json"))["overall"]
new = json.load(open(f"{BASE}/runs/today60/energy_sankey.json"))["overall"]
f = json.load(open(f"{BASE}/runs/may2026/old_flows.json"))


def kpis(path):
    k = json.load(open(path))
    return {n.split(" (")[0] if n.endswith(")") else n: it.get("value") for b in k.values() for c in b.values() for n, it in c.items()}


ko, kn = kpis(f"{BASE}/runs/may2026/all_kpis.json"), kpis(f"{BASE}/runs/today60/all_kpis.json")


def lk(view, label, src=None):
    vals = {}
    for l in view["links"]:
        if l["label"] == label:
            vals[(l["source"], l["target"])] = l["value_kwh"]
    if not vals:
        return None
    first = next(iter(vals))
    return list(vals.values())[0] if len(vals) == 1 else vals[first]


def lks(view, label):
    """Value of a link label (loss links appear twice, comp->loss node and loss node->outdoors: same value)."""
    v = [l["value_kwh"] for l in view["links"] if l["label"] == label]
    return v[0] if v else None


def signed_store(view, label, comp):
    for l in view["links"]:
        if l["label"] == label:
            return l["value_kwh"] if view["nodes"][l["source"]]["name"] == comp else -l["value_kwh"]
    return None


bld_losses_new = sum(lks(new, f"Building.{p}") for p in ("VentilationLossInWatt", "TransmissionLossOpaqueInWatt", "TransmissionLossWindowsAndDoorsInWatt", "GainsLostThroughWindowsInWatt"))
bld_losses_old = (f["hds_delivered"] + f["solar_gains"] + f["internal_gains"]) - (5.555 * (f["thermal_mass_T_end"] - f["thermal_mass_T_start"]))
rows = [
    # (group, flow, old, new, note)
    ("Electricity", "PV electricity (AC) to the meter", lks(old, "PVSystem.ElectricityOutput"), lks(new, "PVSystem.ElectricityOutput"), ""),
    ("Electricity", "Grid import", lks(old, "ElectricityMeter.ElectricityFromGridInWatt"), lks(new, "ElectricityMeter.ElectricityFromGridInWatt"), ""),
    ("Electricity", "Grid export", lks(old, "ElectricityMeter.ElectricityToGridInWatt"), lks(new, "ElectricityMeter.ElectricityToGridInWatt"), ""),
    ("Electricity", "Household electricity", lks(old, "UTSPConnector.ElectricalPowerConsumption"), lks(new, "UTSPConnector.ElectricalPowerConsumption"), "same LPG profile"),
    ("Electricity", "Heat pump electricity, space heating", lks(old, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH"), lks(new, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH"), ""),
    ("Electricity", "Heat pump electricity, hot water", lks(old, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"), lks(new, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"), ""),
    ("Electricity", "Battery charging (AC)", lks(old, "Battery.ChargingPower"), lks(new, "Battery.ChargingPower"), ""),
    ("Electricity", "Battery discharging (AC)", lks(old, "Battery.DischargingPower"), lks(new, "Battery.DischargingPower"), ""),
    ("Electricity", "Battery inverter loss", lks(old, "Battery.InverterLossInWatt"), lks(new, "Battery.InverterLossInWatt"), "old: derived from AC/DC columns"),
    ("Electricity", "Battery cell loss", lks(old, "Battery.CellLossInWatt"), lks(new, "Battery.CellLossInWatt"), "old: derived"),
    ("Electricity", "Battery stored change (+ stored)", signed_store(old, "Battery.StoredEnergyIncreaseInWattHour", "Battery"), signed_store(new, "Battery.StoredEnergyIncreaseInWattHour", "Battery"), "old: derived from SOC"),
    ("Electricity", "Appliance electricity not released indoors", 1771.81, lks(new, "UTSPConnector.ApplianceElectricityNotReleasedIndoorsInWatt"), "old: residual, not output"),
    ("Heat pump", "Ambient heat", lks(old, "MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment"), lks(new, "MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment"), ""),
    ("Heat pump", "Space-heating heat, heat pump side", f["hp_th_sh"], lks(new, "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH"), "today one value at both ends"),
    ("Heat pump", "Space-heating heat, received by the buffer", lks(old, "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH"), lks(new, "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH"), "drawn band"),
    ("Heat pump", "Hot-water heat, heat pump side", f["hp_th_dhw"], lks(new, "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW"), ""),
    ("Heat pump", "Hot-water heat, received by the tank", lks(old, "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW"), lks(new, "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW"), "drawn band"),
    ("Heat pump", "Heat pump: unaccounted loss (link gaps to buffer + tank)", f["hp_th_sh"] - f["buf_from_hp"] + f["hp_th_dhw"] - f["dhw_from_hp"], 0.0, "May 2026 unaccounted loss (grey dashed)"),
    ("Buffer", "Buffer standby loss", lks(old, "SimpleHotWaterStorage.StandbyHeatLoss"), lks(new, "SimpleHotWaterStorage.StandbyHeatLoss"), ""),
    ("Buffer", "Buffer stored change (+ stored)", signed_store(old, "SimpleHotWaterStorage.ThermalEnergyIncreaseInStorage", "SimpleHotWaterStorage"), signed_store(new, "SimpleHotWaterStorage.ThermalEnergyIncreaseInStorage", "SimpleHotWaterStorage"), ""),
    ("Buffer", "Buffer: unaccounted loss", 385.58, 0.0, "May 2026 unaccounted loss (grey dashed)"),
    ("Buffer", "Heating water, buffer -> heat distribution", lks(old, "HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS"), lks(new, "HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS"), ""),
    ("Buffer", "Heat distribution: unaccounted loss", 10.02, 0.0, "May 2026 unaccounted loss (grey dashed)"),
    ("Building", "Heat to the rooms", lks(old, "Building.HeatReceivedInWatt"), lks(new, "Building.HeatReceivedInWatt"), ""),
    ("Building", "Solar gains", lks(old, "Building.SolarGainThroughWindows"), lks(new, "Building.SolarGainThroughWindows"), ""),
    ("Building", "Appliance heat to the building", lks(old, "Building.HeatingByDevices"), lks(new, "Building.HeatingByDevices"), ""),
    ("Building", "Body heat to the building", lks(old, "Building.HeatingByResidents"), lks(new, "Building.HeatingByResidents"), ""),
    ("Building", "Building stored change (+ stored)", signed_store(old, "Building.ThermalMassStoredEnergyIncreaseInWattHour", "Building"), signed_store(new, "Building.ThermalMassStoredEnergyIncreaseInWattHour", "Building"), "old: derived C_m x dT_m"),
    ("Building", "Building losses to outdoors, total", bld_losses_old, bld_losses_new, "old: residual, not output"),
    ("Building", "  transmission, opaque", None, lks(new, "Building.TransmissionLossOpaqueInWatt"), "not output in May 2026"),
    ("Building", "  transmission, windows and doors", None, lks(new, "Building.TransmissionLossWindowsAndDoorsInWatt"), "not output in May 2026"),
    ("Building", "  ventilation", None, lks(new, "Building.VentilationLossInWatt"), "not output in May 2026"),
    ("Building", "  gains lost through windows", None, lks(new, "Building.GainsLostThroughWindowsInWatt"), "not output in May 2026"),
    ("Hot water", "Hot water drawn at the taps", lks(old, "DHWStorage.ThermalPowerConsumptionDHW"), lks(new, "DHWStorage.ThermalPowerConsumptionDHW"), ""),
    ("Hot water", "Tank standby loss", lks(old, "DHWStorage.StandbyHeatLoss"), lks(new, "DHWStorage.StandbyHeatLoss"), ""),
    ("Hot water", "Tank stored change (+ stored)", signed_store(old, "DHWStorage.ThermalEnergyIncreaseInStorage", "DHWStorage"), signed_store(new, "DHWStorage.ThermalEnergyIncreaseInStorage", "DHWStorage"), ""),
    ("Hot water", "Hot-water tank: unaccounted loss", 948.95, 0.0, "May 2026 unaccounted loss (grey dashed)"),
    ("Hot water", "Unmet hot water", None, kn["Unmet DHW heat demand"], "not modelled in May 2026"),
]
hp_el_old = f["hp_el_sh"] + f["hp_el_dhw"]
hp_el_new = lks(new, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH") + lks(new, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW")
hp_th_new = lks(new, "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH") + lks(new, "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW")
krows = [
    ("Heat pump electricity, total (kWh)", hp_el_old, hp_el_new, ""),
    ("Heat pump heat, total, heat pump side (kWh)", f["hp_th_total"], hp_th_new, ""),
    ("SPF heat pump total, heat pump side (-)", f["hp_th_total"] / hp_el_old, hp_th_new / hp_el_new, "(SH+DHW heat)/(SH+DHW electricity)"),
    ("SPF space heating, KPI (-)", ko["Seasonal performance factor of SH heat pump"], kn["Seasonal performance factor of SH heat pump"], "all_kpis.json"),
    ("SPF hot water (-)", f["hp_th_dhw"] / f["hp_el_dhw"], lks(new, "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW") / lks(new, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"), ""),
    ("Mean flow temperature SH heat pump (°C)", ko["Mean flow temperature of SH heat pump"], kn["Mean flow temperature of SH heat pump"], "KPI, includes idle steps"),
    ("Max flow temperature SH heat pump (°C)", ko["Max flow temperature of SH heat pump"], kn["Max flow temperature of SH heat pump"], "KPI"),
    ("Theoretical heating demand (kWh)", ko["Theoretical heating demand"], kn["Theoretical heating demand"], "KPI"),
    ("Internal gains (kWh)", ko["Internal energy gains"], kn["Internal energy gains"], "KPI"),
    ("Total electricity consumption (kWh)", ko["Total electricity consumption"], kn["Total electricity consumption"], "KPI"),
    ("PV yield (kWh/kWp)", lks(old, "PVSystem.ElectricityOutput") / 22.27228, lks(new, "PVSystem.ElectricityOutput") / 22.27228, "22.27 kWp both"),
    ("Self-consumption rate (%)", ko["Self-consumption rate of electricity"], kn["Self-consumption rate of electricity"], "KPI"),
    ("Self-sufficiency rate (%)", ko["Self-sufficiency rate of electricity"], kn["Self-sufficiency rate of electricity"], "KPI"),
    ("Battery round trip (%)", 100 * lks(old, "Battery.DischargingPower") / lks(old, "Battery.ChargingPower"), 100 * lks(new, "Battery.DischargingPower") / lks(new, "Battery.ChargingPower"), "AC out / AC in"),
    ("Battery losses (kWh)", ko["Battery losses"], kn["Battery losses"], "KPI"),
    ("Lowest indoor air temperature (°C)", ko["Minimum building indoor air temperature reached"], kn["Minimum building indoor air temperature reached"], "KPI"),
    ("Highest indoor air temperature (°C)", ko["Maximum building indoor air temperature reached"], kn["Maximum building indoor air temperature reached"], "KPI"),
    ("Degree-hours below 20 °C set point (K h)", ko["Temperature deviation of building indoor air temperature being below set temperature 20.0 Celsius"],
     kn["Temperature deviation of building indoor air temperature being below set temperature 20.0 Celsius"], "KPI"),
    ("Degree-hours above 25 °C (K h)", ko["Temperature deviation of building indoor air temperature being above set temperature 25.0 Celsius"],
     kn["Temperature deviation of building indoor air temperature being above set temperature 25.0 Celsius"], "KPI"),
    ("Unmet hot water (kWh)", None, kn["Unmet DHW heat demand"], "May 2026: not modelled; tank min 28.6 °C, 116 h below 40 °C"),
    ("Heat pump starts (-)", None, kn["Number of heat pump starts"], "May 2026 KPI 'cycles' was always 0 (fixed by #1095)"),
]


def fmt(v, d=1):
    return "n/a" if v is None else f"{v:,.{d}f}"


def change(o, n):
    if o is None or n is None:
        return "n/a", "n/a", None
    a = n - o
    r = (a / abs(o) * 100) if abs(o) >= 1.0 else None
    return f"{a:+,.1f}", ("n/a" if r is None else f"{r:+.1f} %"), r


lines = ["| Group | Flow | May 2026 (kWh) | Today (kWh) | Change (kWh) | Change (%) | Note |", "|---|---|---:|---:|---:|---:|---|"]
csv_rows = []
for g, name, o, n, note in rows:
    a, r, rv = change(o, n)
    lines.append(f"| {g} | {name} | {fmt(o)} | {fmt(n)} | {a} | {r} | {note} |")
    csv_rows.append([g, name, o, n, None if o is None or n is None else n - o, rv, note])
lines += ["", "| KPI | May 2026 | Today | Change | Change (%) | Note |", "|---|---:|---:|---:|---:|---|"]
for name, o, n, note in krows:
    d = 2 if "SPF" in name else 1
    a, r, rv = change(o, n)
    lines.append(f"| {name} | {fmt(o, d)} | {fmt(n, d)} | {a if d == 1 else ('n/a' if a == 'n/a' else f'{n - o:+.2f}')} | {r} | {note} |")
    csv_rows.append(["KPI", name, o, n, None if o is None or n is None else n - o, rv, note])
open(f"{BASE}/comparison_table.md", "w").write("\n".join(lines) + "\n")
with open(f"{BASE}/comparison_table.csv", "w", newline="") as h:
    w = csv.writer(h)
    w.writerow(["group", "flow_or_kpi", "may2026", "today", "change_abs", "change_percent", "note"])
    w.writerows(csv_rows)
# top moves: energy flows above 100 kWh in either version, by |relative change|
moves = sorted([r for r in csv_rows if r[0] != "KPI" and r[5] is not None and max(abs(r[2]), abs(r[3])) > 100], key=lambda r: -abs(r[5]))
for r in moves[:12]:
    print(f"{r[1]:48s} {r[2]:10.1f} -> {r[3]:10.1f}  {r[5]:+7.1f} %")

# mapping table
m = ["| Flow (today's link label) | May 2026 column(s) / KPI and how it was computed |", "|---|---|"]
for l in old["links"]:
    nodes = old["nodes"]
    if nodes[l["target"]]["name"] == "outdoors":
        continue
    m.append(f"| {l['label']} ({nodes[l['source']]['name']} -> {nodes[l['target']]['name']}) | {l['may2026_source']} |")
m += ["| Building.TransmissionLossOpaqueInWatt, ...WindowsAndDoors, VentilationLossInWatt, GainsLostThroughWindowsInWatt | **not output in May 2026.** Drawn as the building's unaccounted loss = heat to the rooms + solar gains + internal gains + released thermal-mass heat (18,567.9 kWh). |",
      "| UTSPConnector.ApplianceElectricityNotReleasedIndoorsInWatt | **not output in May 2026.** Drawn as the household's unaccounted loss: electricity + body heat - appliance heat - body heat to the building (1,771.8 kWh). |",
      "| (unmet hot water, today a KPI and a red stub) | **not modelled in May 2026.** Proxy only: DHWStorage - WaterMeanTemperatureInStorage min 28.6 °C, 116 h below 40 °C. |",
      "| (unaccounted losses, grey dashed) heat pump link gaps, buffer, heat distribution, hot-water tank | in - out - stored change of the drawn flows of that component: 83.5, 385.6, 10.0 and 948.9 kWh. The May 2026 outputs do not close there. No unaccounted gains occurred. |",
      "| PVSystem.SolarPowerOnModulesInWatt, ModuleAndInverterLossInWatt | not output in May 2026; cut from both diagrams (today's family style), so not compared. |"]
open(f"{BASE}/mapping_table.md", "w").write("\n".join(m) + "\n")

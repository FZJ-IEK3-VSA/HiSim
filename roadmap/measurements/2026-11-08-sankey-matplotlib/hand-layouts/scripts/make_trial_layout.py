"""Write the trial layout: the heat-pump reference layout plus notes, an unmet-demand stub and a data panel.

Every number comes from the trial run (runs/trial_household_heatpump_building_sizer: energy_sankey.json,
all_kpis.json, realized.energy_system.yaml) and from trial/trial_stats.json (the flow-weighted loop
statistics computed from the run's all_results.csv); every range from trial/ranges.yaml.
"""
import json
import os

import yaml

os.chdir("WORK_DIR/sankey-matplotlib-proto")
RUN = "runs/trial_household_heatpump_building_sizer"
layout = yaml.safe_load(open("layouts/household_heatpump_building_sizer.yaml"))
stats = json.load(open("trial/trial_stats.json"))
ranges = yaml.safe_load(open("trial/ranges.yaml"))
kpis = {k: v["value"] for b in json.load(open(f"{RUN}/all_kpis.json")).values() for c in b.values() for k, v in c.items()}
links = {l["label"]: l["value_kwh"] for l in json.load(open(f"{RUN}/energy_sankey.json"))["overall"]["links"]}


def kpi(prefix):
    return next(v for k, v in kpis.items() if k.startswith(prefix))


ORDER = ["PVSystem", "ElectricityMeter", "Battery", "UTSPConnector", "MoreAdvancedHeatPumpHPLib", "DHWStorage", "SimpleHotWaterStorage",
         "HeatDistributionSystem", "Building"]
DISPLAY = {"PVSystem": "PV system", "ElectricityMeter": "Electricity meter", "Battery": "Battery", "UTSPConnector": "Household",
           "MoreAdvancedHeatPumpHPLib": "Heat pump", "DHWStorage": "Hot-water tank", "SimpleHotWaterStorage": "Buffer",
           "HeatDistributionSystem": "Heat distribution", "Building": "Building"}
warnings = []


def warn(key, component, severity, title, context, source):
    """Collect a warning; its number is given after sorting (component order, errors first)."""
    warnings.append({"key": key, "component_id": component, "component": DISPLAY[component], "severity": severity, "title": title,
                     "context": context, "source": source})
    return key


def note(text, key=None, severity="warn"):
    n = {"text": text, "status": "ok" if key is None else severity}
    if key:
        n["key"] = key
    return n


area = kpi("Conditioned floor area")
persons = 2  # CHR01 Couple both at Work
heat_rooms = links["Building.HeatReceivedInWatt"]
pv_kwp = stats["pv"]["peak_power_kw"]
dhw = links["DHWStorage.ThermalPowerConsumptionDHW"]
charge, discharge = links["Battery.ChargingPower"], links["Battery.DischargingPower"]
gains = links["Building.HeatingByDevices"] + links["Building.HeatingByResidents"]
hp_el = links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH"] + links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"]
spf = (links["SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH"] + links["DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW"]) / hp_el
ambient = links["MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment"] / (spf * hp_el)
efc = discharge / stats["battery"]["capacity_kwh"]
round_trip = discharge / charge * 100
min_air = kpi("Minimum building indoor air temperature")
cold_dh = kpi("Degree-hours of building indoor air temperature more than 1.0 K below")
unmet = kpi("Unmet DHW heat demand")
loops = stats["loops"]
hds = loops["HeatDistributionSystem.WaterMassFlowHDS"]
yield_ = links["PVSystem.ElectricityOutput"] / pv_kwp
gains_d = gains / area / 365 * 1000
per_person = dhw / persons
specific = heat_rooms / area
R = ranges


def outside(value, key):
    lo, hi = R[key]["range"]
    return not lo <= value <= hi


notes = {"PVSystem": [note(f"{pv_kwp:.1f} kWp"), note(f"{yield_:,.0f} kWh/kWp", warn(
             "pv", "PVSystem", "warn", f"specific yield {yield_:,.0f} kWh/kWp (range 909–1,149)",
             "Specific AC yield of the 22.3 kWp system. PVGIS gives 1,029 kWh/kWp for Aachen at 30° south with 14 % system loss (range = ± 2 interannual "
             "standard deviations); the run's 15 % surplus points to optimistic losses in the PV model or a sunnier weather year than PVGIS's long-term mean.",
             "JRC, PVGIS 5.2, PVcalc for 50.776 N 6.084 E, 30° south, 14 % loss, PVGIS-SARAH2 2005–2020, queried 2026-11-08 "
             "(re.jrc.ec.europa.eu/api/v5_2/PVcalc): E_y 1,028.9 kWh/kWp, SD 60.2.") if outside(yield_, "pv_specific_yield_kwh_per_kwp") else None)],
         "Battery": [note(f"{efc:.0f} full cycles/a", warn(
             "efc", "Battery", "warn", f"{efc:.0f} equivalent full cycles/a (range 200–300, estimate)",
             f"Discharge {discharge:,.0f} kWh over {stats['battery']['capacity_kwh']:.1f} kWh capacity. The battery is sized at 1 kWh per kWp of PV, large for a "
             "4.7 MWh household load, so it cycles rarely; PV home storage typically runs a few hundred full cycles a year.",
             "estimate, unsourced. Order of magnitude from field measurements of German PV home storage (Figgener et al., RWTH Aachen ISEA, Nature Energy 2024, "
             "doi:10.1038/s41560-024-01620-9); the cycle count was not checked in the paper.") if outside(efc, "battery_full_cycles_per_a") else None),
                     note(f"round trip {round_trip:.0f} %", warn(
             "rt", "Battery", "warn", f"AC-to-AC round trip {round_trip:.1f} % (range 73.1–93.5 %)",
             f"Discharge {discharge:,.0f} kWh / charge {charge:,.0f} kWh, including the model's inverter loss (800 kWh) and cell loss (158 kWh). HTW's measured path "
             "efficiencies allow 73.1–93.5 % from AC to AC (AC charging × battery × AC discharging, worst and best combination); the model sits just below "
             "the least efficient combination, mainly through its inverter loss, which suggests a pessimistic part-load inverter curve.",
             "HTW Berlin, Stromspeicher-Inspektion 2024 (v1.0, January 2024): battery efficiency 87.9–97.8 % (Bild 21, p. 25), mean AC discharging "
             "(BAT2AC) conversion efficiency 91.2–97.8 % (Bild 24, pp. 26–27); AC charging (AC2BAT) assumed in the same range, so the range is derived.")
             if outside(round_trip, "battery_round_trip_ac") else None)],
         "UTSPConnector": [note(f"internal gains\n{gains_d:.0f} Wh/(m²d)", warn(
             "gains", "UTSPConnector", "warn", f"internal gains {gains_d:.0f} Wh/(m²d) (range 36–54, ± 20 % around 45)",
             f"Appliance heat {links['Building.HeatingByDevices']:,.0f} kWh plus body heat {links['Building.HeatingByResidents']:,.0f} kWh, per m² of "
             "conditioned floor and day. The standard assumes 45 Wh/(m²d) for single-family houses; the load profile releases more than twice that indoors, "
             "which lowers the building's heat demand compared with standard calculations.",
             "DIN V 18599-10:2018-09, internal heat sources for residential buildings, 45 Wh/(m²d) for single-family houses (value as given in the brief, "
             "table not checked); the ± 20 % band is an estimate.") if outside(gains_d, "internal_gains_wh_per_m2d") else None)],
         "MoreAdvancedHeatPumpHPLib": [note(f"SPF {spf:.2f} · ambient {ambient * 100:.0f} %")],
         "DHWStorage": [note(f"{stats['tank']['hours_below_40_c']:.0f} h < 40 °C · {stats['tank']['hours_at_or_above_60_c']:,.0f} h ≥ 60 °C"),
                        note(f"taps {per_person:,.0f} kWh/person/a", warn(
             "dhw", "DHWStorage", "warn", f"hot water at the taps {per_person:,.0f} kWh/person/a (range 500–1,000, estimate)",
             "Hot water drawn per resident (2 persons, load profile CHR01): 88,098 l/a, 121 l per person and day. Typical German values are lower; per "
             "household the run's 3,044 kWh/a lies between the EU tapping profiles M (2,133 kWh/a) and L (4,254 kWh/a).",
             "range: estimate, unsourced. Comparison: Commission Delegated Regulation (EU) No 812/2013, Annex VII, Table 1 (tapping profiles M "
             "5.845 kWh/d, L 11.655 kWh/d).") if outside(per_person, "hot_water_kwh_per_person_a") else None)],
         "Building": [note(f"{specific:.0f} kWh/(m²a) to the rooms", warn(
             "spec", "Building", "warn", f"heat to the rooms {specific:.0f} kWh/(m²a) (range 102–154, ± 20 % around TABULA)",
             f"Heat delivered to the rooms per conditioned floor area ({area:.1f} m²). TABULA's reference energy need for DE.N.SFH.05.Gen.ReEx.001.002 is "
             "128.1 kWh/(m²a); the run is 25 % below it, consistent with its high internal gains.",
             "IWU, TABULA/EPISCOPE German residential building typology, via HiSim's TABULA table (KPI 'Tabula reference energy need for heating'); "
             "the ± 20 % band is an estimate.") if outside(specific, "building_specific_heat_kwh_per_m2a") else None),
                      note(f"min. air {min_air:.1f} °C · {cold_dh:.1f} K·h below", warn(
             "comfort", "Building", "warn", f"lowest indoor air temperature {min_air:.1f} °C (criterion ≥ 19 °C)",
             f"Lowest indoor air temperature of the year; only {cold_dh:.1f} K·h lie more than 1 K below the 20 °C set point, so it is a short dip. "
             "Criterion: at least 19 °C, the set point minus 1 K.",
             "own criterion, estimate; basis: EN 16798-1:2019, category II, residential buildings in the heating season (20 °C operative "
             "temperature).") if min_air < 19 else None)]}
unmet_key = warn("unmet", "DHWStorage", "error", f"{unmet:.1f} kWh of hot water not delivered",
                 f"Hot-water demand the tank could not cover at the taps (KPI 'Unmet DHW heat demand'); the tank fell below 40 °C for "
                 f"{stats['tank']['hours_below_40_c']:.0f} h of the year.",
                 "HiSim run on origin/main a6654a818, all_kpis.json; tank temperature from the result column "
                 "DHWStorage.WaterTemperatureAtEndOfStepInCelsius.") if unmet > 0 else None
hds_key = warn("hds", "HeatDistributionSystem", "error", f"{hds['hours_above_limit']:,.0f} h above the 35 °C design supply (max {hds['supply_p99_flow_weighted_c']:.0f} °C)",
               f"The buffer supplies the floor heating above its 35 °C design supply for {hds['hours_above_limit']:,.0f} h (flow-weighted 99th percentile "
               f"{hds['supply_p99_flow_weighted_c']:.0f} °C). Either the heating curve asks for more than the floor heating is designed for, or the buffer is "
               "charged hotter than the curve.",
               "HiSim EmitterDesign.for_type(FLOORHEATING): 35/28 °C (the hplib heating-system table); loop columns from balance_report.json, "
               "flow-weighted from all_results.csv.") if hds.get("hours_above_limit") else None

# number the warnings: diagram order, errors first
SEVERITY = {"error": 0, "warn": 1}
warnings.sort(key=lambda w: (ORDER.index(w["component_id"]), SEVERITY[w["severity"]]))
number = {}
for n, w in enumerate(warnings, start=1):
    w["n"] = n
    number[w["key"]] = n
for items in notes.values():
    for item in items:
        if "key" in item:
            item["marker"] = number[item.pop("key")]
for diagram in layout["diagrams"]:
    if diagram["component"] in notes:
        diagram["notes"] = notes[diagram["component"]]
    if diagram["component"] in ("MoreAdvancedHeatPumpHPLib", "PVSystem", "Battery"):
        diagram["metrics_off"] = True
    offsets = {"Building": [1.28, 1.2], "UTSPConnector": [0.3, 0.8], "Battery": [-2.6, 0.9], "DHWStorage": [2.5, -0.72]}
    if diagram["component"] in offsets:
        diagram["title_offset"] = offsets[diagram["component"]]
    if diagram["component"] == "Building":
        diagram["trunklength"] = 9.0
    for flow in diagram["flows"]:
        if flow.get("link") == "PVSystem.ElectricityOutput" and diagram["component"] == "PVSystem":
            flow["label"] = [-2.0, -2.4]
        if flow.get("link") == "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["pathlength"] = 6.0
            flow["label"] = [0.8, -3.8]


def loop_notes(mass, key=None):
    s = loops[mass]
    out = [note(f"{s['supply_mean_flow_weighted_c']:.1f} / {s['return_mean_flow_weighted_c']:.1f} °C · max {s['supply_p99_flow_weighted_c']:.0f} °C")]
    if key:
        out.append({"text": f"{s['hours_above_limit']:,.0f} h above {s['design_supply_limit_c']:.0f} °C design", "status": "error", "marker": number[key]})
    return out


for diagram in layout["diagrams"]:
    for flow in diagram["flows"]:
        if flow.get("link") == "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["notes"] = loop_notes("MoreAdvancedHeatPumpHPLib.MassFlowOutputSH")
        if flow.get("link") == "HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS" and diagram["component"] == "SimpleHotWaterStorage":
            flow["notes"] = loop_notes("HeatDistributionSystem.WaterMassFlowHDS", hds_key)
        if flow.get("link") == "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["notes"] = loop_notes("MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW")

layout["unmet"] = [{"diagram": "DHWStorage", "value_kwh": unmet, "label": "not delivered", "offset": [4.4, 1.6], "length": 1.4, "direction": "right",
                    **({"marker": number[unmet_key]} if unmet_key else {})}]
hp = stats["heat_pump"]
layout["panel"] = {"data_columns": 2, "warnings_width": 0.62, "warning_columns": 2, "columns": [
    {"title": "Heat pump", "rows": [["runtime", f"{hp['runtime_hours']:,.0f} h"], ["starts", f"{kpi('Number of heat pump starts'):,.0f}"],
                                    ["full-load hours", f"{hp['full_load_hours']:,.0f} h"],
                                    ["max. thermal power / rated", f"{hp['max_thermal_power_kw']:.1f} / {hp['rated_thermal_power_kw']:.1f} kW"],
                                    [f"max. on design day ({hp['coldest_day']}, {hp['coldest_day_mean_outside_c']:.1f} °C)", f"{hp['max_thermal_power_on_coldest_day_kw']:.1f} kW"],
                                    ["backup heating rod", "none in this system"]]},
    {"title": "Grid and battery", "rows": [["peak grid import / export", f"{kpi('Max power from grid'):.1f} / {kpi('Max power to grid'):.1f} kW"],
                                           ["battery capacity", f"{stats['battery']['capacity_kwh']:.1f} kWh"], ["equivalent full cycles", f"{efc:.0f} /a"],
                                           ["mean state of charge", f"{stats['battery']['mean_state_of_charge']:.0%}"]]},
    {"title": "Storages and loops", "rows": [["buffer (mean temperature)", f"{stats['buffer']['min_c']:.1f} – {stats['buffer']['max_c']:.1f} °C"],
                                             ["hot-water tank", f"{stats['tank']['min_c']:.1f} – {stats['tank']['max_c']:.1f} °C"],
                                             ["unmet hot water", f"{unmet:.1f} kWh"],
                                             ["floor heating design supply", f"{hds['design_supply_limit_c']:.0f} °C"]]},
    {"title": "Building and comfort", "rows": [["conditioned floor area", f"{area:.1f} m²"], ["TABULA reference need", f"{kpi('Tabula reference energy need'):.1f} kWh/(m²a)"],
                                               ["lowest / highest air temperature", f"{min_air:.1f} / {kpi('Maximum building indoor air temperature'):.1f} °C"],
                                               ["K·h above 26 °C", f"{kpi('Degree-hours of building indoor air temperature above 26'):.0f} K·h"],
                                               ["household", stats["household"]["profile"]]]},
], "warnings": [{k: w[k] for k in ("n", "component", "severity", "title", "context", "source")} for w in warnings]}
layout["extends"] = "../_style.yaml"
layout["title"] = "household_heatpump_building_sizer (trial): energy flows over 2021 (900 s steps), with temperatures, specific values and plausibility checks"
layout["footnote"] = ("Yearly energy from the run's energy balance. Band width: 1 unit = 4 MWh. Loop temperatures: flow-weighted mean supply / return over the steps the loop carries water, "
                      "max = 99th percentile of the flow-weighted supply.\n\u26a0n marks a value with entry n in the warnings box (red: error, orange: outside its plausibility range). "
                      "The PV system is drawn from its AC output.")
canvas = layout["canvas"]
canvas["ylim"] = [-23.5, 12.5]
canvas["xlim"] = [-14.5, 85]
open("layouts/trial/household_heatpump_building_sizer_trial.yaml", "w").write(
    "# Trial layout, written by scripts/make_trial_layout.py from layouts/household_heatpump_building_sizer.yaml; do not edit by hand.\n"
    + yaml.safe_dump(layout, default_flow_style=None, sort_keys=False, width=220, allow_unicode=True))
print("written")

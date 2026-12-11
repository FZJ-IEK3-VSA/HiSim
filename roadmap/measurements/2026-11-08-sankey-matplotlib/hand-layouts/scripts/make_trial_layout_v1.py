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


def check(value, key, text, fmt, sep=" · "):
    """A note for a specific value: warn with the range and its source when outside the range."""
    r = ranges[key]
    lo, hi = r["range"]
    note = {"text": text.format(fmt.format(value)), "status": "ok"}
    if not lo <= value <= hi:
        note["status"] = "warn"
        note["detail"] = f"range {fmt.format(lo)}–{fmt.format(hi)}{sep}{r['short']}{' (est.)' if r.get('estimate') else ''}"
    return note


area = kpi("Conditioned floor area")
persons = 2  # CHR01 Couple both at Work
heat_rooms = links["Building.HeatReceivedInWatt"]
pv_kwp = stats["pv"]["peak_power_kw"]
dhw = links["DHWStorage.ThermalPowerConsumptionDHW"]
charge, discharge = links["Battery.ChargingPower"], links["Battery.DischargingPower"]
gains = links["Building.HeatingByDevices"] + links["Building.HeatingByResidents"]
spf = (links["SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH"] + links["DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW"]) / (
    links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH"] + links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"])
efc = discharge / stats["battery"]["capacity_kwh"]
min_air = kpi("Minimum building indoor air temperature")
cold_dh = kpi("Degree-hours of building indoor air temperature more than 1.0 K below")
loops = stats["loops"]

ambient = links["MoreAdvancedHeatPumpHPLib.ThermalPowerInputFromEnvironment"] / (spf * (links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH"] + links["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW"]))
notes = {
    "Building": [check(heat_rooms / area, "building_specific_heat_kwh_per_m2a", "{} kWh/(m²a) to the rooms", "{:.0f}"),
                 {"text": f"min. air {min_air:.1f} °C", "status": "warn" if min_air < 19 else "ok",
                  "detail": f"criterion ≥ 19 °C (est.) · {cold_dh:.1f} K·h > 1 K below set"}],
    "PVSystem": [{"text": f"{pv_kwp:.1f} kWp", "status": "ok"},
                 check(links["PVSystem.ElectricityOutput"] / pv_kwp, "pv_specific_yield_kwh_per_kwp", "{} kWh/kWp", "{:,.0f}")],
    "Battery": [check(efc, "battery_full_cycles_per_a", "{} full cycles/a", "{:.0f}"),
                check(discharge / charge * 100, "battery_round_trip", "round trip {} %", "{:.0f}")],
    "MoreAdvancedHeatPumpHPLib": [check(spf, "heat_pump_spf", "SPF {} · ambient " + f"{ambient:.0%}".replace("%", " %"), "{:.2f}")],
    "UTSPConnector": [check(gains / area / 365 * 1000, "internal_gains_wh_per_m2d", "internal gains\n{} Wh/(m²d)", "{:.0f}", sep="\n")],
    "DHWStorage": [{"text": f"{stats['tank']['hours_below_40_c']:.0f} h < 40 °C · {stats['tank']['hours_at_or_above_60_c']:,.0f} h ≥ 60 °C", "status": "ok",
                    "detail": "taps < 40 °C · legionella ≥ 60 °C\n(DVGW W 551)"},
                   check(dhw / persons, "hot_water_kwh_per_person_a", "taps {} kWh/person/a", "{:,.0f}")],
}
for diagram in layout["diagrams"]:
    if diagram["component"] in notes:
        diagram["notes"] = [{k: v for k, v in n.items() if v is not None} for n in notes[diagram["component"]]]
    if diagram["component"] in ("MoreAdvancedHeatPumpHPLib", "PVSystem", "Battery"):
        diagram["metrics_off"] = True
    offsets = {"Building": [1.28, 1.7], "UTSPConnector": [0.3, 0.8], "Battery": [-2.6, 1.1], "DHWStorage": [2.5, -0.72]}
    if diagram["component"] in offsets:
        diagram["title_offset"] = offsets[diagram["component"]]
    if diagram["component"] == "Building":
        diagram["trunklength"] = 9.0
    for flow in diagram["flows"]:
        if flow.get("link") == "PVSystem.ElectricityOutput" and diagram["component"] == "PVSystem":
            flow["label"] = [-2.0, -2.7]
        if flow.get("link") == "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["pathlength"] = 7.0
            flow["label"] = [0.8, -4.6]


def loop_note(mass, with_limit=False):
    """The loop's temperatures as notes: flow-weighted supply / return and max; red hours above the design supply."""
    s = loops[mass]
    notes = [{"text": f"{s['supply_mean_flow_weighted_c']:.1f} / {s['return_mean_flow_weighted_c']:.1f} °C · max {s['supply_p99_flow_weighted_c']:.0f} °C", "status": "ok"}]
    if with_limit and s.get("hours_above_limit"):
        notes.append({"text": f"{s['hours_above_limit']:,.0f} h above {s['design_supply_limit_c']:.0f} °C design", "status": "error"})
    return notes


for diagram in layout["diagrams"]:
    for flow in diagram["flows"]:
        if flow.get("link") == "SimpleHotWaterStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputSH" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["notes"] = loop_note("MoreAdvancedHeatPumpHPLib.MassFlowOutputSH")
        if flow.get("link") == "HeatDistributionSystem.loop HeatDistributionSystem.WaterMassFlowHDS" and diagram["component"] == "SimpleHotWaterStorage":
            flow["notes"] = loop_note("HeatDistributionSystem.WaterMassFlowHDS", with_limit=True)
        if flow.get("link") == "DHWStorage.loop MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW" and diagram["component"] == "MoreAdvancedHeatPumpHPLib":
            flow["notes"] = loop_note("MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW")

layout["unmet"] = [{"diagram": "DHWStorage", "value_kwh": kpi("Unmet DHW heat demand"), "label": "not delivered (unmet hot water)",
                    "offset": [4.4, 1.6], "length": 1.4, "direction": "right"}]
hp = stats["heat_pump"]
layout["panel"] = {"height_in": 1.75, "columns": [
    {"title": "Heat pump", "rows": [["runtime", f"{hp['runtime_hours']:,.0f} h"], ["starts", f"{kpi('Number of heat pump starts'):,.0f}"],
                                    ["full-load hours", f"{hp['full_load_hours']:,.0f} h"],
                                    ["max. thermal power vs rated", f"{hp['max_thermal_power_kw']:.1f} / {hp['rated_thermal_power_kw']:.1f} kW"],
                                    [f"max. on design day ({hp['coldest_day']}, {hp['coldest_day_mean_outside_c']:.1f} °C)", f"{hp['max_thermal_power_on_coldest_day_kw']:.1f} kW"],
                                    ["backup heating rod", "none in this system"]]},
    {"title": "Grid and battery", "rows": [["peak grid import", f"{kpi('Max power from grid'):.1f} kW"], ["peak grid export", f"{kpi('Max power to grid'):.1f} kW"],
                                           ["battery capacity", f"{stats['battery']['capacity_kwh']:.1f} kWh"], ["equivalent full cycles", f"{efc:.0f} /a"],
                                           ["mean state of charge", f"{stats['battery']['mean_state_of_charge']:.0%}"]]},
    {"title": "Storages and loops", "rows": [["buffer (mean temperature)", f"{stats['buffer']['min_c']:.1f} – {stats['buffer']['max_c']:.1f} °C"],
                                             ["hot-water tank", f"{stats['tank']['min_c']:.1f} – {stats['tank']['max_c']:.1f} °C"],
                                             ["unmet hot water", f"{kpi('Unmet DHW heat demand'):.1f} kWh"],
                                             ["floor heating design supply", f"{loops['HeatDistributionSystem.WaterMassFlowHDS']['design_supply_limit_c']:.0f} °C"],
                                             ["loop temperatures", "flow-weighted supply / return"]]},
    {"title": "Building and comfort", "rows": [["conditioned floor area", f"{area:.1f} m²"], ["TABULA reference need", f"{kpi('Tabula reference energy need'):.1f} kWh/(m²a)"],
                                               ["lowest / highest air temperature", f"{min_air:.1f} / {kpi('Maximum building indoor air temperature'):.1f} °C"],
                                               ["K·h above 26 °C", f"{kpi('Degree-hours of building indoor air temperature above 26'):.0f} K·h"],
                                               ["household", stats["household"]["profile"]]]},
]}
layout["extends"] = "../_style.yaml"
layout["title"] = "household_heatpump_building_sizer (trial): energy flows over 2021 (900 s steps), with temperatures, specific values and plausibility checks"
layout["footnote"] = ("Yearly energy from the run's energy balance. Band width: 1 unit = 4 MWh. Loop temperatures: flow-weighted mean supply / return over the steps the loop carries water, "
                      "max = 99th percentile of the flow-weighted supply;\nred = hours above the emitter's design supply. ⚠ = outside the plausibility range (small text: range and source; see README). "
                      "The PV system is drawn from its AC output.")
canvas = layout["canvas"]
canvas["ylim"] = [-23.5, 12.5]
canvas["xlim"] = [-14.5, 85]
open("layouts/trial/household_heatpump_building_sizer_trial.yaml", "w").write(
    "# Trial layout, written by scripts/make_trial_layout.py from layouts/household_heatpump_building_sizer.yaml; do not edit by hand.\n"
    + yaml.safe_dump(layout, default_flow_style=None, sort_keys=False, width=220, allow_unicode=True))
print("written")

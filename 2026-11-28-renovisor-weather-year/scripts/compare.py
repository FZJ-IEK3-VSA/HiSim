"""Tabulate the energy KPIs of every run under out/ against the shipped-weather run of the same request."""
import json, glob, os, re
D = "WORK_DIR/renovisor-weather-year/out"
WANT = [
    ("Theoretical heating demand (Building)", "heating demand (building) kWh"),
    ("Solar energy gains (Building)", "solar gains through windows kWh"),
    ("PV production", "PV production kWh"),
    ("Total thermal energy delivered (SolarThermalSystem)", "solar-thermal heat delivered kWh"),
    ("Total electrical input energy of SH heat pump (MoreAdvancedHeatPumpHPLib)", "SH heat pump electricity kWh"),
    ("DHW heat pump total electricity consumption (MoreAdvancedHeatPumpHPLib)", "DHW heat pump electricity kWh"),
    ("Total Gas consumption (energy) (CondensingGasBoiler)", "gas consumption kWh"),
    ("Total energy from grid (ElectricityMeter)", "electricity from grid kWh"),
    ("Total energy to grid (ElectricityMeter)", "electricity to grid kWh"),
    ("Purchased energy consumption for simulated period", "purchased (final) energy kWh"),
    ("Self-sufficiency rate of electricity", "electricity self-sufficiency %"),
]
rows = {}
for d in sorted(glob.glob(f"{D}/*__*")):
    req, var = os.path.basename(d).split("__")
    f = f"{d}/results/all_kpis.json"
    if not os.path.exists(f):
        continue
    flat = {}
    for cats in json.load(open(f)).values():
        for es in cats.values():
            for k, e in es.items():
                if isinstance(e, dict):
                    flat[k] = e.get("value")
    vals = {label: flat.get(k) for k, label in WANT}
    r = json.load(open(f"{d}/result.json"))["kpis"]
    vals["result.json energy_demand kWh/a"] = r["energy_demand_in_kilowatt_hour_per_year"]["value"]
    vals["result.json emissions kg CO2/a"] = r["emissions_in_kg_co2_per_year"]["value"]
    rows.setdefault(req, {})[var] = vals
order = ["nsrdb_2019_shipped", "sarah3irr_2019", "pvgis_2019", "pvgis_tmy"]
for req, by_var in rows.items():
    vars_ = [v for v in order if v in by_var]
    print(f"\n### {req}\n")
    print("| quantity | " + " | ".join(vars_) + " |")
    print("|---|" + "---|" * len(vars_))
    base = by_var.get("nsrdb_2019_shipped", {})
    for label in list(by_var[vars_[0]].keys()):
        cells = []
        for v in vars_:
            x = by_var[v].get(label)
            b = base.get(label)
            if x is None:
                cells.append("–"); continue
            s = f"{x:,.0f}" if abs(x) >= 100 else f"{x:.1f}"
            if v != "nsrdb_2019_shipped" and b not in (None, 0) and abs(b) > 1e-9:
                s += f" ({(x / b - 1) * 100:+.1f} %)"
            cells.append(s)
        if all(c in ("–", "0.0") for c in cells):
            continue
        print(f"| {label} | " + " | ".join(cells) + " |")

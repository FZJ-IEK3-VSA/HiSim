"""Extract the before/after table of the emitter PR 2 measurement from finished RenoVisor run directories.

Usage: PYTHONPATH=<after worktree> python measure.py <runs dir> <label> [<label> ...]
Reads realized.energy_system.yaml and results/all_kpis.json of each run; computes T_dd and T_max with the
after worktree's hisim.renovisor.emitters from the realized record, so the before runs are judged by the same law.
"""
import json
import sys
from pathlib import Path

from hisim.energy_system.loader import load_energy_system
from hisim.renovisor.emitters import GeneratorReach, RealizedDesignDay

KPIS = {
    "SCOP (SH)": "Seasonal performance factor of SH heat pump",
    "SH electricity kWh": "Total electrical input energy of SH heat pump",
    "DHW electricity kWh": "DHW heat pump total electricity consumption",
    "SH heat kWh": "Heating output energy of SH heat pump",
    "purchased kWh": "Purchased energy consumption for simulated period",
    "h < set-0.5K (season)": "Hours of building indoor air temperature more than 0.5 K below its heating set temperature in the heating season",
    "K h < set-0.5K": "Degree-hours of building indoor air temperature more than 0.5 K below its heating set temperature in the heating season",
    "min air °C (season)": "Minimum building indoor air temperature in the heating season",
    "p5 air °C (season)": "5th percentile of building indoor air temperature in the heating season",
    "(b) h supply < curve-2K": "Hours of heat distribution supply more than 2.0 K below the heating curve in the heating season",
    "(c) h emitter short": "Hours of emitter heat below the building's ideal heating demand",
    "(c) kWh emitter short": "Energy of emitter heat below the building's ideal heating demand",
    "(d) rod kWh": "Electrical input energy of the backup heating rod",
    "(d) rod share %": "Share of the heat pump's heat from the backup heating rod",
    "starts": "Number of heat pump starts",
}


def kpi_values(path: Path) -> dict:
    found = {}

    def walk(node):
        if isinstance(node, dict):
            if "name" in node and "value" in node:
                found[node["name"]] = node["value"]
                return
            for child in node.values():
                walk(child)

    walk(json.loads(path.read_text()))
    return found


def row(run: Path) -> dict:
    model = load_energy_system(run / "realized.energy_system.yaml")
    c = model.components
    weather = c["Weather"].config
    hdc = c["HeatDistributionController"].config
    curve = c["HeatingCurveController"].config
    hp = c["MoreAdvancedHeatPumpHPLib"].config
    t_dd = RealizedDesignDay.supply_temperature_in_celsius(curve)
    t_max = GeneratorReach.maximal_supply_temperature_in_celsius("MoreAdvancedHeatPumpHPLib", hp)
    out = {
        "design temperature °C": weather["heating_reference_temperature_in_celsius"],
        "heating load L W": hdc["heating_load_of_building_in_watt"],
        "emitters": hdc["heating_system"],
        "Q_n W": hdc["emitter_design_load_in_watt"],
        "T_dd °C": t_dd,
        "T_max °C": t_max,
        "flag T_dd > T_max": t_dd > t_max,
        "HP flow (rating) °C": hp["flow_temperature_in_celsius"],
        "HP rated W": hp["set_thermal_output_power_in_watt"],
    }
    values = kpi_values(run / "results" / "all_kpis.json")
    for label, name in KPIS.items():
        out[label] = values.get(name)
    return out


def fmt(value):
    if isinstance(value, float):
        return f"{value:.2f}" if abs(value) < 100 else f"{value:.0f}"
    return str(value)


def main() -> None:
    runs = Path(sys.argv[1])
    labels = sys.argv[2:]
    for request in ("mockup", "ie_envelope_hp_kept_radiators", "ie_unrenovated_hp_kept_radiators"):
        rows = {label: row(runs / label / request) for label in labels if (runs / label / request / "results").is_dir()}
        print(f"\n### {request}\n")
        print("| quantity | " + " | ".join(rows) + " |")
        print("|---|" + "---|" * len(rows))
        keys = next(iter(rows.values())).keys()
        for key in keys:
            print(f"| {key} | " + " | ".join(fmt(r[key]) for r in rows.values()) + " |")


main()

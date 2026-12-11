"""Collect the per-case numbers of the buffer-sizing study into results.csv / results.json.

Reads raw/<tag>.kpis.json, raw/<tag>.columns.csv.gz, raw/<tag>.investment_cost_co2_footprint.csv and
raw/<tag>.meta.json for every tag found, and prints a table.
"""
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
HEAT_PUMP_KW = 7.7807522

KPI_NAMES = {
    "starts_all": "Number of heat pump starts",
    "starts_sh": "Number of space-heating starts",
    "heating_hours_sh": "Heating hours of SH heat pump",
    "spf_sh": "Seasonal performance factor of SH heat pump",
    "heat_out_sh_kwh": "Heating output energy of SH heat pump",
    "el_sh_kwh": "Total electrical input energy of SH heat pump",
    "el_dhw_kwh": "DHW heat pump total electricity consumption",
    "el_rod_kwh": "Electrical input energy of the backup heating rod",
    "buffer_loss_kwh": "Standby heat loss of Hot water storage",
    "hds_heat_kwh": "Thermal output energy of heat distribution system",
    "theoretical_heat_demand_kwh": "Theoretical heating demand",
    "degree_hours_1k_below": "Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature",
    "deviation_below_20": "Temperature deviation of building indoor air temperature being below set temperature 20.0 Celsius",
    "min_indoor_c": "Minimum building indoor air temperature reached",
    "max_indoor_c": "Maximum building indoor air temperature reached",
    "mean_flow_c": "Mean flow temperature of SH heat pump",
    "total_el_kwh": "Total electricity consumption",
    "grid_kwh": "Total energy from grid",
}


def flat_kpis(path: Path) -> dict:
    """Return {kpi name without the '(Component)' suffix: value} from an all_kpis.json."""
    out = {}

    def walk(node):
        if isinstance(node, dict):
            if "value" in node and "unit" in node and "name" in node:
                out[re.sub(r" \([^)]*\)$", "", node["name"])] = node["value"]
                return
            for value in node.values():
                walk(value)

    walk(json.loads(path.read_text()))
    return out


def runs(mask: np.ndarray) -> np.ndarray:
    """Return the lengths (in steps) of the runs of True in a boolean array."""
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return edges[1::2] - edges[::2]


def column(frame: pd.DataFrame, fragment: str) -> pd.Series:
    """Return the one column whose name contains fragment."""
    hits = [c for c in frame.columns if fragment in c]
    if len(hits) != 1:
        raise KeyError(f"{fragment}: {hits}")
    return frame[hits[0]]


def case_numbers(tag: str) -> dict:
    """Return the study numbers of one case."""
    meta = json.loads((RAW / f"{tag}.meta.json").read_text())
    kpis = flat_kpis(RAW / f"{tag}.kpis.json")
    row = {"tag": tag, "wall_min": round(meta["wall_seconds"] / 60, 1)}
    for key, name in KPI_NAMES.items():
        row[key] = kpis.get(name)
    realized = (RAW / f"{tag}.realized.energy_system.yaml").read_text()
    volumes = re.findall(r"volume_heating_water_storage_in_liter: ([0-9.]+)", realized)
    row["buffer_l"] = float(volumes[-1])
    row["l_per_kw"] = round(row["buffer_l"] / HEAT_PUMP_KW, 1)
    invest = pd.read_csv(RAW / f"{tag}.investment_cost_co2_footprint.csv", sep=";")
    row["buffer_invest_eur_run_table"] = float(invest.loc[invest["Component"] == "SimpleHotWaterStorage", "Investment [EUR]"].iloc[0])
    row["buffer_invest_eur_IE_16_per_l"] = round(16.0 * row["buffer_l"], 0)

    frame = pd.read_csv(RAW / f"{tag}.columns.csv.gz", index_col=0, parse_dates=True)
    step_s = (frame.index[1] - frame.index[0]).total_seconds()
    state = column(frame, "OnOffStateHeatpump").to_numpy()
    sh_power = column(frame, "ThermalOutputPowerSH").to_numpy()
    sh_runs = runs(state == 1) * step_s / 3600.0
    any_runs = runs(state != 0) * step_s / 3600.0
    off_runs = runs(state == 0) * step_s / 3600.0
    days = pd.Series(sh_power > 0, index=frame.index).resample("D").max().astype(bool)
    row["heating_days"] = int(days.sum())
    row["sh_runs_counted"] = int(len(sh_runs))
    row["sh_starts_per_heating_day"] = round(len(sh_runs) / max(1, row["heating_days"]), 2)
    row["mean_sh_run_h"] = round(float(sh_runs.mean()), 2) if len(sh_runs) else None
    row["median_sh_run_h"] = round(float(np.median(sh_runs)), 2) if len(sh_runs) else None
    row["hp_runs_any_mode"] = int(len(any_runs))
    row["hp_runs_per_heating_day"] = round(len(any_runs) / max(1, row["heating_days"]), 2)
    row["mean_hp_run_h"] = round(float(any_runs.mean()), 2) if len(any_runs) else None
    row["mean_hp_off_h"] = round(float(off_runs.mean()), 2) if len(off_runs) else None
    row["sh_runs_shorter_than_1h"] = int((sh_runs < 1.0 - 1e-9).sum())
    row["any_runs_shorter_than_1h"] = int((any_runs < 1.0 - 1e-9).sum())
    row["off_periods_shorter_than_1h"] = int((off_runs[1:-1] < 1.0 - 1e-9).sum()) if len(off_runs) > 2 else 0
    ratio = column(frame, "ActualPartLoadRatioSh").to_numpy()
    on_steps = ratio > 0
    row["mean_part_load_ratio_when_on"] = round(float(ratio[on_steps].mean()), 3) if on_steps.any() else None
    row["full_load_hours_sh"] = round(float(ratio.sum() * step_s / 3600.0), 0)
    buffer_t = column(frame, "SimpleHotWaterStorage - WaterMeanTemperatureInStorage")
    heating = buffer_t[pd.Series(sh_power > 0, index=frame.index).resample("D").transform("max").astype(bool).to_numpy()]
    row["buffer_mean_c_heating_days"] = round(float(heating.mean()), 2)
    row["buffer_max_c"] = round(float(buffer_t.max()), 1)
    row["indoor_min_c_columns"] = round(float(column(frame, "Building - TemperatureIndoorAir [").min()), 2)
    if row["spf_sh"] is None and row["el_sh_kwh"]:
        row["spf_sh"] = row["heat_out_sh_kwh"] / row["el_sh_kwh"]
    return row


def main() -> None:
    tags = sorted(p.name[: -len(".meta.json")] for p in RAW.glob("*.meta.json") if not p.name.startswith("probe"))
    if len(sys.argv) > 1:
        tags = [t for t in tags if any(t.startswith(a) for a in sys.argv[1:])]
    rows = [case_numbers(t) for t in tags]
    table = pd.DataFrame(rows).set_index("tag")
    for col in table.columns:
        if table[col].dtype == float:
            table[col] = table[col].round(3)
    table.to_csv(HERE / "results.csv")
    (HERE / "results.json").write_text(json.dumps(rows, indent=1, default=float))
    with pd.option_context("display.max_columns", None, "display.width", 250):
        print(table.T)


if __name__ == "__main__":
    main()

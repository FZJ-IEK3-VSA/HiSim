"""Collect the prototype's per-case numbers into results.csv and print a markdown table.

Reads raw/<tag>.kpis.json, raw/<tag>.columns.csv.gz and raw/<tag>.meta.json for every tag found.
"""
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"

KPI_NAMES = {
    "starts_all": "Number of heat pump starts",
    "starts_sh": "Number of space-heating starts",
    "spf_sh": "Seasonal performance factor of SH heat pump",
    "heat_out_sh_kwh": "Heating output energy of SH heat pump",
    "el_sh_kwh": "Total electrical input energy of SH heat pump",
    "el_dhw_kwh": "DHW heat pump total electricity consumption",
    "el_rod_kwh": "Electrical input energy of the backup heating rod",
    "buffer_loss_kwh": "Standby heat loss of Hot water storage",
    "hds_heat_kwh": "Thermal output energy of heat distribution system",
    "degree_hours_1k_below": "Degree-hours of building indoor air temperature more than 1.0 K below its heating set temperature",
    "min_indoor_c": "Minimum building indoor air temperature reached",
    "mean_flow_c": "Mean flow temperature of SH heat pump",
}


def flat_kpis(path: Path) -> dict:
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
    padded = np.concatenate(([False], mask, [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return edges[1::2] - edges[::2]


def column(frame: pd.DataFrame, fragment: str) -> pd.Series:
    hits = [c for c in frame.columns if fragment in c]
    if len(hits) != 1:
        raise KeyError(f"{fragment}: {hits}")
    return frame[hits[0]]


def case_numbers(tag: str) -> dict:
    meta = json.loads((RAW / f"{tag}.meta.json").read_text())
    kpis = flat_kpis(RAW / f"{tag}.kpis.json")
    row = {"tag": tag, "wall_s": round(meta["wall_seconds"])}
    for key, name in KPI_NAMES.items():
        row[key] = kpis.get(name)
    frame = pd.read_csv(RAW / f"{tag}.columns.csv.gz", index_col=0, parse_dates=True)
    step_s = (frame.index[1] - frame.index[0]).total_seconds()
    state = column(frame, "OnOffStateHeatpump").to_numpy()
    sh_power = column(frame, "ThermalOutputPowerSH").to_numpy()
    any_runs = runs(state != 0) * step_s / 3600.0
    sh_runs = runs(state == 1) * step_s / 3600.0
    row["hp_runs"] = int(len(any_runs))
    row["mean_run_h"] = round(float(any_runs.mean()), 2) if len(any_runs) else None
    row["median_sh_run_h"] = round(float(np.median(sh_runs)), 2) if len(sh_runs) else None
    row["runs_shorter_than_10min"] = int((any_runs < 10 / 60 - 1e-9).sum())
    on = sh_power > 0
    row["mean_sh_power_when_on_kw"] = round(float(sh_power[on].mean()) / 1000, 2) if on.any() else None
    ratio = column(frame, "ActualPartLoadRatioSh").to_numpy()
    row["mean_ratio_when_on"] = round(float(ratio[ratio > 0].mean()), 3) if (ratio > 0).any() else None
    row["share_of_on_steps_at_floor"] = None
    buffer_t = column(frame, "SimpleHotWaterStorage - WaterMeanTemperatureInStorage")
    row["buffer_mean_c"] = round(float(buffer_t.mean()), 2)
    row["buffer_max_c"] = round(float(buffer_t.max()), 1)
    row["buffer_min_c"] = round(float(buffer_t.min()), 1)
    row["indoor_min_c"] = round(float(column(frame, "Building - TemperatureIndoorAir [").min()), 2)
    if row["spf_sh"] is None and row["el_sh_kwh"]:
        row["spf_sh"] = row["heat_out_sh_kwh"] / row["el_sh_kwh"]
    return row


def main() -> None:
    tags = sorted(p.name[: -len(".kpis.json")] for p in RAW.glob("*.kpis.json"))
    rows = [case_numbers(tag) for tag in tags]
    frame = pd.DataFrame(rows)
    frame.to_csv(HERE / "results.csv", index=False)
    with pd.option_context("display.max_columns", 50, "display.width", 250):
        print(frame.T.to_string())


if __name__ == "__main__":
    main()

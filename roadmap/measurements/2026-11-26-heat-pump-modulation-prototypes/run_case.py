"""Run one buffer-sizing case and keep only the KPIs and a handful of columns.

Usage: run_case.py <energy_system.yaml> <simulation.yaml> <case_tag>

Writes raw/<case_tag>.kpis.json, raw/<case_tag>.columns.csv.gz, raw/<case_tag>.meta.json and
deletes the run's result directory afterwards (disk is scarce).
"""
import json
import shutil
import sys
import time
from pathlib import Path

from hisim.energy_system.executor import run_energy_system

OUT = Path(__file__).resolve().parent / "raw"
KEEP = (
    "OnOffStateHeatpump",
    "CounterOnOff",
    "ThermalOutputPowerSH",
    "ElectricalInputPowerSH",
    "ActualPartLoadRatioSh",
    "WaterTemperatureInStorage",
    "WaterMeanTemperatureInStorage",
    "HeatLossInWatt",
    "HeatToHeatedZoneInWatt",
    "TemperatureIndoorAir",
    "State_SH",
    "TemperatureOutside",
    "ThermalOutputPowerDHW",
    "ElectricalInputPowerDHW",
    "ElectricalInputPowerHeatingRod",
)


def main() -> None:
    es_path, params_path, tag = sys.argv[1], sys.argv[2], sys.argv[3]
    started = time.time()
    built = run_energy_system(es_path, params_path)
    wall_s = time.time() - started
    simulator = built.simulator
    result_dir = Path(simulator.get_simulation_parameters().result_directory)
    frame = simulator.results_data_frame
    columns = [c for c in frame.columns if any(k in c for k in KEEP)]
    OUT.mkdir(exist_ok=True)
    frame[columns].astype("float32").to_csv(OUT / f"{tag}.columns.csv.gz", compression="gzip")
    kpi_files = list(result_dir.rglob("all_kpis.json"))
    if kpi_files:
        shutil.copy(kpi_files[0], OUT / f"{tag}.kpis.json")
    for name in ("investment_cost_co2_footprint.csv", "realized.energy_system.yaml"):
        found = list(result_dir.rglob(name))
        if found:
            shutil.copy(found[0], OUT / f"{tag}.{name}")
    meta = {
        "tag": tag,
        "energy_system": es_path,
        "params": params_path,
        "wall_seconds": round(wall_s, 1),
        "all_columns": list(frame.columns),
        "result_dir": str(result_dir),
    }
    (OUT / f"{tag}.meta.json").write_text(json.dumps(meta, indent=1))
    shutil.rmtree(result_dir, ignore_errors=True)
    print(f"DONE {tag} in {wall_s:.0f} s")


if __name__ == "__main__":
    main()

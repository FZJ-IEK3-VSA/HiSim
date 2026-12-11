"""Run the May 2026 HiSim household_heatpump_building_sizer setup for 2021 at 60 s and dump per-column yearly summaries.

Run from the old worktree with PYTHONPATH=<worktree>. Writes column_summary.json (sum of positive and
negative parts in the column's own unit x hours, min, max, mean, unit) and a full-resolution pickle that is
deleted once the mapping is done.
"""
import json
import os
import sys

import numpy as np

WT = "WORKTREE"
OUT = "WORK_DIR/sankey-may2026/runs/may2026"
sys.path.insert(0, WT)
os.chdir(os.path.join(WT, "system_setups"))

from hisim import hisim_main  # noqa: E402
from hisim.simulationparameters import SimulationParameters  # noqa: E402
from hisim.postprocessingoptions import PostProcessingOptions  # noqa: E402

if os.environ.get("SMOKE"):
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    OUT = OUT + "_smoke"
    os.makedirs(OUT, exist_ok=True)
else:
    params = SimulationParameters.full_year(year=2021, seconds_per_timestep=60)
for opt in (PostProcessingOptions.COMPUTE_OPEX, PostProcessingOptions.COMPUTE_CAPEX, PostProcessingOptions.COMPUTE_KPIS,
            PostProcessingOptions.WRITE_KPIS_TO_JSON, PostProcessingOptions.EXPORT_TO_CSV,
            PostProcessingOptions.WRITE_COMPONENT_CONFIGS_TO_JSON, PostProcessingOptions.EXPORT_MONTHLY_RESULTS):
    params.post_processing_options.append(opt)
params.logging_level = 3

my_sim = hisim_main.initialize_from_python(path_to_module=os.path.join(WT, "system_setups", "household_heatpump_building_sizer.py"),
                                           my_simulation_parameters=params)
hisim_main.run_simulation(my_sim, path_to_module="household_heatpump_building_sizer.py")

df = my_sim.results_data_frame
hours_per_step = 60 / 3600.0
summary = {}
for col, out in zip(df.columns, my_sim.all_outputs):
    v = df[col].to_numpy(dtype=float)
    summary[col] = {
        "unit": str(out.unit.value if hasattr(out.unit, "value") else out.unit),
        "load_type": str(out.load_type.value if hasattr(out.load_type, "value") else out.load_type),
        "positive_sum_x_h": float(np.nansum(np.clip(v, 0, None)) * hours_per_step),
        "negative_sum_x_h": float(np.nansum(np.clip(v, None, 0)) * hours_per_step),
        "min": float(np.nanmin(v)), "max": float(np.nanmax(v)), "mean": float(np.nanmean(v)),
        "n_nan": int(np.isnan(v).sum()),
    }
with open(os.path.join(OUT, "column_summary.json"), "w", encoding="utf-8") as f:
    json.dump(summary, f, indent=1)
df.to_pickle(os.path.join(OUT, "results_full.pkl.gz"))
print("RESULT DIR", my_sim._simulation_parameters.result_directory if hasattr(my_sim, "_simulation_parameters") else "")
print("DONE")

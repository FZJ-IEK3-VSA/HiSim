"""Run one energy-system variant, recording the passes per step, the wall time and the columns the comparison needs.

Usage: run_variant.py <energy_system.yaml> <simulation.yaml> <label>
Writes results/<label>/ : columns.pkl (selected result columns), run_stats.json.
"""
import json
import sys
import time
from pathlib import Path

import hisim.simulator as simulator_module
from hisim.postprocessing import postprocessing_main
from hisim.energy_system.executor import run_energy_system

OUT = Path("WORK_DIR/stratified-solar-94/results")
KEEP_COMPONENTS = ("DHWStorage", "SolarThermalSystem", "SolarThermalSystemController", "MoreAdvancedHeatPumpHPLib",
                   "HeatPumpControllerDHW", "CondensingGasBoiler", "ModulatingBoilerController", "Weather")
DROP_FIELDS = ("Cumulative",)

energy_system, simulation, label = sys.argv[1], sys.argv[2], sys.argv[3]
result_directory = OUT / label
passes = []
timing = {}

original_step = simulator_module.Simulator.process_one_timestep


def counting_step(self, timestep, previous_stsv):
    """Record the passes of every step."""
    result = original_step(self, timestep, previous_stsv)
    passes.append(result[1])
    if timestep == 0:
        timing["loop_start"] = time.time()
    return result


simulator_module.Simulator.process_one_timestep = counting_step
original_run = postprocessing_main.PostProcessor.run


def saving_run(self, ppdt):
    """Save the selected columns and the run statistics into the result directory, then post-process as usual."""
    timing["loop_end"] = time.time()
    frame = ppdt.results
    keep = [c for c in frame.columns if c.split(" - ")[0] in KEEP_COMPONENTS and not any(d in c for d in DROP_FIELDS)]
    frame[keep].to_pickle(result_directory / "columns.pkl")
    stats = {
        "label": label,
        "steps": len(passes),
        "total_passes": int(sum(passes)),
        "mean_passes": sum(passes) / max(len(passes), 1),
        "max_passes": max(passes) if passes else 0,
        "steps_above_10_passes": sum(1 for p in passes if p > 10),
        "loop_wall_time_s": timing["loop_end"] - timing["loop_start"],
        "wall_time_s": timing["loop_end"] - timing["start"],
    }
    (result_directory / "run_stats.json").write_text(json.dumps(stats, indent=1))
    import numpy as np  # pylint: disable=import-outside-toplevel
    np.save(result_directory / "passes.npy", np.asarray(passes, dtype=np.int16))
    return original_run(self, ppdt)


postprocessing_main.PostProcessor.run = saving_run
timing["start"] = time.time()
run_energy_system(energy_system, simulation, result_directory=str(result_directory))
print("done", label, json.loads((result_directory / "run_stats.json").read_text()))

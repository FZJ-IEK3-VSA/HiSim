"""Run one energy-system variant, recording passes per step, selected columns and the cylinder's own time in one run.

Combines ../scripts/run_variant.py (passes, columns, run_stats.json) and ../scripts/time_variant.py (timing.json: the
cylinder's i_simulate, the layer step inside it, the loop). Every file lands in the run's result directory, the only
place HiSim's write guard allows.

Usage: run_variant_timed.py <energy_system.yaml> <simulation.yaml> <label>
Writes upward/results/<label>/: columns.pkl, run_stats.json, passes.npy, timing.json.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

import hisim.simulator as simulator_module
from hisim.components import simple_water_storage
from hisim.components.stratified_dhw_storage import layers, storage
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing import postprocessing_main

import os
OUT = Path(os.environ.get("RESULTS_ROOT", "WORK_DIR/stratified-substep/upward/results"))
KEEP_COMPONENTS = ("DHWStorage", "SolarThermalSystem", "SolarThermalSystemController", "MoreAdvancedHeatPumpHPLib",
                   "HeatPumpControllerDHW", "CondensingGasBoiler", "ModulatingBoilerController")
DROP_FIELDS = ("Cumulative",)

energy_system, simulation, label = sys.argv[1], sys.argv[2], sys.argv[3]
result_directory = OUT / label
passes = []
marks = {}
acc = {"cylinder_i_simulate_s": 0.0, "cylinder_calls": 0, "layer_step_s": 0.0, "layer_step_calls": 0, "substeps": 0}


def timed(cls, name, key_s, key_n):
    """Wrap cls.name so its wall time and call count accumulate in acc."""
    original = getattr(cls, name)

    def wrapper(self, *args, **kwargs):
        t = time.perf_counter()
        try:
            return original(self, *args, **kwargs)
        finally:
            acc[key_s] += time.perf_counter() - t
            acc[key_n] += 1
    setattr(cls, name, wrapper)


timed(simple_water_storage.SimpleDHWStorage, "i_simulate", "cylinder_i_simulate_s", "cylinder_calls")
timed(storage.StratifiedDHWStorage, "i_simulate", "cylinder_i_simulate_s", "cylinder_calls")
original_layer_step = layers.StratifiedLayers.step


def counted_layer_step(self, *args, **kwargs):
    """Time the layer step and count the sub-steps it ran."""
    t = time.perf_counter()
    result = original_layer_step(self, *args, **kwargs)
    acc["layer_step_s"] += time.perf_counter() - t
    acc["layer_step_calls"] += 1
    acc["substeps"] += result.number_of_substeps
    return result


layers.StratifiedLayers.step = counted_layer_step
original_step = simulator_module.Simulator.process_one_timestep


def counting_step(self, timestep, previous_stsv):
    """Record the passes of every step and mark the loop's start."""
    if timestep == 0:
        marks["loop_start"] = time.perf_counter()
    result = original_step(self, timestep, previous_stsv)
    passes.append(result[1])
    return result


simulator_module.Simulator.process_one_timestep = counting_step
original_run = postprocessing_main.PostProcessor.run


def saving_run(self, ppdt):
    """Save columns, run statistics and timing into the result directory, then post-process as usual."""
    loop_s = time.perf_counter() - marks["loop_start"]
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
        "loop_wall_time_s": loop_s,
        "wall_time_s": time.perf_counter() - marks["start"],
    }
    (result_directory / "run_stats.json").write_text(json.dumps(stats, indent=1))
    np.save(result_directory / "passes.npy", np.asarray(passes, dtype=np.int16))
    acc["loop_s"] = loop_s
    acc["label"] = label
    (result_directory / "timing.json").write_text(json.dumps(acc, indent=1))
    return original_run(self, ppdt)


postprocessing_main.PostProcessor.run = saving_run
marks["start"] = time.perf_counter()
run_energy_system(energy_system, simulation, result_directory=str(result_directory))
print("done", label, json.loads((result_directory / "run_stats.json").read_text()), json.dumps(acc))

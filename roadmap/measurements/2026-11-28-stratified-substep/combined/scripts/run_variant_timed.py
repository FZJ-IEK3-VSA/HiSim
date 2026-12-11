"""Run one energy-system variant, recording passes, selected columns, the cylinder's own time and per-pass n counters.

Copy of ../../upward/scripts/run_variant_timed.py (same timing: the cylinder's i_simulate, the layer step inside it,
the loop) with RESULTS_ROOT defaulting to combined/results, Weather kept, and pass-level counters of the sub-step
rule in timing.json:
- passes_flow_free: passes with Co_max = 0 (no coil flow, no tap demand); passes_flow_free_n1: of those, n = 1;
- passes_courant_above_floor: passes where ceil(Co_max) > floor (floor = ceil(dt / length) for FIXED_LENGTH and
  COMBINED, else 1); passes_running_max_above: passes where n > max(floor, ceil(Co_max)), the running maximum's raise;
- steps_mixed_flow: steps with both a flow-free and a flowing pass (where COMBINED switches between 1 and >= floor).
Every file lands in the run's result directory, the only place HiSim's write guard allows.

Usage: run_variant_timed.py <energy_system.yaml> <simulation.yaml> <label>
"""
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np

import hisim.simulator as simulator_module
from hisim.components import simple_water_storage
from hisim.components.stratified_dhw_storage import layers, storage
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing import postprocessing_main

OUT = Path(os.environ.get("RESULTS_ROOT", "WORK_DIR/stratified-substep/combined/results"))
KEEP_COMPONENTS = ("DHWStorage", "SolarThermalSystem", "SolarThermalSystemController", "MoreAdvancedHeatPumpHPLib",
                   "HeatPumpControllerDHW", "CondensingGasBoiler", "ModulatingBoilerController", "Weather")
DROP_FIELDS = ("Cumulative",)

energy_system, simulation, label = sys.argv[1], sys.argv[2], sys.argv[3]
result_directory = OUT / label
passes = []
marks = {"timestep": -1}
acc = {"cylinder_i_simulate_s": 0.0, "cylinder_calls": 0, "layer_step_s": 0.0, "layer_step_calls": 0, "substeps": 0,
       "passes_flow_free": 0, "passes_flow_free_n1": 0, "passes_courant_above_floor": 0, "passes_running_max_above": 0,
       "steps_mixed_flow": 0}
step_flags = {"flow": False, "free": False}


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
    """Time the layer step, count its sub-steps, and classify the pass's n (outside the timed span)."""
    t = time.perf_counter()
    result = original_layer_step(self, *args, **kwargs)
    acc["layer_step_s"] += time.perf_counter() - t
    acc["layer_step_calls"] += 1
    n = result.number_of_substeps
    acc["substeps"] += n
    co = result.largest_courant_number_of_step
    if co == 0.0:
        acc["passes_flow_free"] += 1
        acc["passes_flow_free_n1"] += n == 1
        step_flags["free"] = True
    else:
        step_flags["flow"] = True
        rule = self.substep_rule
        floor = 1
        if self.substeps_enabled and rule in getattr(layers.StratifiedLayers, "RULES_WITH_A_SUBSTEP_LENGTH", (layers.SubstepRule.FIXED_LENGTH,)):
            floor = int(math.ceil(self.seconds_per_timestep / self.longest_substep_in_seconds - 1e-12))
        courant_n = max(1, int(math.ceil(co - 1e-12)))
        acc["passes_courant_above_floor"] += courant_n > floor
        acc["passes_running_max_above"] += n > max(floor, courant_n)
    return result


layers.StratifiedLayers.step = counted_layer_step
original_step = simulator_module.Simulator.process_one_timestep


def counting_step(self, timestep, previous_stsv):
    """Record the passes of every step, the steps with flowing and flow-free passes, and mark the loop's start."""
    if timestep == 0:
        marks["loop_start"] = time.perf_counter()
    step_flags["flow"] = step_flags["free"] = False
    result = original_step(self, timestep, previous_stsv)
    acc["steps_mixed_flow"] += step_flags["flow"] and step_flags["free"]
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
        "steps_forced": sum(1 for p in passes if p >= 13),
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

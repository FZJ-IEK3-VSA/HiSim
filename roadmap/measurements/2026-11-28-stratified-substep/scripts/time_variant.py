"""Run one variant and time the DHW cylinder's own work: i_simulate of the cylinder class and the layer step inside it.

Usage: time_variant.py <energy_system.yaml> <simulation.yaml> <label>
Writes timing/<label>.json.
"""
import json
import sys
import time
from pathlib import Path

import hisim.simulator as simulator_module
from hisim.components import simple_water_storage
from hisim.components.stratified_dhw_storage import layers, storage
from hisim.energy_system.executor import run_energy_system
from hisim.postprocessing import postprocessing_main

OUT = Path("WORK_DIR/stratified-substep/timing")
energy_system, simulation, label = sys.argv[1], sys.argv[2], sys.argv[3]
acc = {"cylinder_i_simulate_s": 0.0, "cylinder_calls": 0, "layer_step_s": 0.0, "layer_step_calls": 0, "substeps": 0}
timing = {}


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
    return original


timed(simple_water_storage.SimpleDHWStorage, "i_simulate", "cylinder_i_simulate_s", "cylinder_calls")
if "StratifiedDHWStorage" in Path(energy_system).read_text() or "stratified" in energy_system:
    timed(storage.StratifiedDHWStorage, "i_simulate", "cylinder_i_simulate_s", "cylinder_calls")
    original_layer_step = timed(layers.StratifiedLayers, "step", "layer_step_s", "layer_step_calls")

original_step = simulator_module.Simulator.process_one_timestep


def first_step(self, timestep, previous_stsv):
    """Mark the start of the loop."""
    if timestep == 0:
        timing["loop_start"] = time.perf_counter()
    return original_step(self, timestep, previous_stsv)


simulator_module.Simulator.process_one_timestep = first_step
original_run = postprocessing_main.PostProcessor.run


def end_loop(self, ppdt):
    """Mark the end of the loop and write the timing."""
    loop_s = time.perf_counter() - timing["loop_start"]
    acc["loop_s"] = loop_s
    acc["label"] = label
    (OUT / ("run_" + label) / "timing.json").write_text(json.dumps(acc, indent=1))
    return original_run(self, ppdt)


postprocessing_main.PostProcessor.run = end_loop
run_energy_system(energy_system, simulation, result_directory=str(OUT / ("run_" + label)))
print(json.dumps(acc))

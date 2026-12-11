"""Run one energy-system YAML through run_energy_system (what hisim_main does), counting passes and forced steps.

Usage: run.py <worktree> <energy_system.yaml> <simulation.yaml> <out_dir>
"""
import json, sys, time
from pathlib import Path
import numpy as np

wt, es, sp, out = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
out.mkdir(parents=True, exist_ok=True)
import hisim
assert str(Path(hisim.__file__).resolve()).startswith(wt), hisim.__file__
from hisim import simulator
from hisim.energy_system.executor import run_energy_system

passes, forced = [], []
orig = simulator.Simulator.process_one_timestep
def counting(self, *a, **k):
    r = orig(self, *a, **k); passes.append(r[1]); forced.append(bool(r[2])); return r
simulator.Simulator.process_one_timestep = counting
t0 = time.perf_counter()
err = None
try:
    built = run_energy_system(es, sp, result_directory=str(out / "results"))
    sim = built.simulator
except Exception as e:  # keep the frame of a run whose post-processing check fails
    import traceback; err = traceback.format_exc()
    sim = None
info = {"wt": wt, "es": es, "sp": sp, "error": err, "wall_s": round(time.perf_counter() - t0, 1)}
pa = np.array(passes); fa = np.array(forced)
info.update(steps=len(pa), mean_passes=float(pa.mean()), max_passes=int(pa.max()), forced_steps=int(fa.sum()))
np.save(out / "passes.npy", pa); np.save(out / "forced.npy", fa)
if sim is not None:
    sim.results_data_frame.to_pickle(out / "results.pkl")
    info["dt"] = sim._simulation_parameters.seconds_per_timestep
(out / "info.json").write_text(json.dumps(info, indent=1))
print(json.dumps({k: v for k, v in info.items() if k != "error"}))
if err: print(err)

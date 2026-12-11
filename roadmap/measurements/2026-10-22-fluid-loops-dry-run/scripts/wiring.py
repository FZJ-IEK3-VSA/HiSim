"""Build every energy-system YAML (no run) and dump the hydronic wiring: per component its class, its
storage-position config fields, and every input of unit kg/s or a water temperature with its resolved source.

Usage: wiring.py <worktree> <out.json> <yaml> [<yaml> ...]
"""
import json, sys, traceback
from pathlib import Path

wt, out = sys.argv[1], Path(sys.argv[2])
import hisim
assert str(Path(hisim.__file__).resolve()).startswith(wt), hisim.__file__
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim.energy_system.executor import build_energy_system
from hisim.calculation_scope import CalculationScope

HYDRO_WORDS = ("Water", "MassFlow", "Mass", "Temperature")
res = {}
for es in sys.argv[3:]:
    entry = {}
    try:
        with CalculationScope.open(label=es, run_directory=str(out.parent / "tmp" / Path(es).name)):
            sp = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
            sp.result_directory = str(out.parent / "tmp" / Path(es).name)
            built = build_energy_system(es, sp)
            sim = built.simulator
            for w in sim.wrapped_components:
                sim.connect_everything_automatically(
                    source_component_list=[wp.my_component for wp in sim.wrapped_components], target_component=w.my_component
                ) if w.connect_automatically else None
            for w in sim.wrapped_components:
                c = w.my_component
                cfg = c.config if hasattr(c, "config") else None
                fields = {}
                if cfg is not None:
                    for k in dir(cfg):
                        if k.startswith("_"):
                            continue
                        if any(s in k for s in ("position", "mass_flow", "temperature_difference", "with_domestic", "heating_system", "pump", "lift", "spread")):
                            try:
                                v = getattr(cfg, k)
                            except Exception:
                                continue
                            if callable(v):
                                continue
                            fields[k] = str(v)
                ins = []
                for i in c.inputs:
                    ins.append({
                        "field": i.field_name, "unit": str(i.unit), "load": str(i.loadtype), "mandatory": i.is_mandatory,
                        "src": f"{i.src_object_name}.{i.src_field_name}" if i.src_object_name else None,
                    })
                outs = [o.field_name for o in c.outputs if o.unit == lt.Units.KG_PER_SEC]
                entry[c.component_name] = {"class": f"{type(c).__module__}.{type(c).__name__}", "cfg": fields, "inputs": ins, "flow_outputs": outs}
    except Exception:
        entry = {"error": traceback.format_exc()[-3000:]}
    res[es] = entry
    print(es, "error" if "error" in entry else len(entry), flush=True)
out.write_text(json.dumps(res, indent=1))

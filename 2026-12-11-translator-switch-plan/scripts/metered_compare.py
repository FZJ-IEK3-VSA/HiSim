"""Compare the composed gas file without battery/control against the grouped twin's metered_directly option."""
import copy, sys
from pathlib import Path
import yaml
sys.path.insert(0, ".")
from hisim.energy_system.assemblies.twins import COMPOSED_TWINS
from hisim.energy_system.executor import build_energy_system
from hisim.energy_system.loader import dump_energy_system
from hisim.simulationparameters import SimulationParameters
from tests.assemblies.twin_gate import TwinGate

stem = sys.argv[1]
out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)
grouped = yaml.safe_load(Path(f"energy_systems/{stem}.grouped.energy_system.yaml").read_text())
grouped["variants"]["electricity_management"]["selected"] = "metered_directly"
twin_path = out / f"{stem}.metered.energy_system.yaml"
twin_path.write_text(yaml.safe_dump(grouped, sort_keys=False))
composed = yaml.safe_load(Path(f"energy_systems/{stem}.composed.energy_system.yaml").read_text())
for key in ("battery", "control"):
    composed["imports"].pop(key)
for entry in [*composed["components"].values(), *composed["imports"].values()]:
    if "optional-bind" in entry:
        entry["optional-bind"] = {k: v for k, v in entry["optional-bind"].items() if v not in ("battery", "control")}
        if not entry["optional-bind"]:
            del entry["optional-bind"]
composed_path = out / f"{stem}.metered.composed.energy_system.yaml"
composed_path.write_text(yaml.safe_dump(composed, sort_keys=False))
params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
gate = TwinGate(entry=COMPOSED_TWINS[stem], neutral_swaps=(), g7_component="", g7_line={})
docs = {}
for key, path in (("twin", twin_path), ("composed", composed_path)):
    built = build_energy_system(path, params)
    docs[key] = yaml.safe_load(dump_energy_system(built.model))["components"]
twin = {n: gate.renamed_entry(e) for n, e in docs["twin"].items()}
comp = {gate.renamed(n): gate.renamed_entry(e) for n, e in docs["composed"].items()}
print("twin only:", sorted(set(twin) - set(comp)), "composed only:", sorted(set(comp) - set(twin)))
for name in sorted(set(twin) & set(comp)):
    if twin[name] != comp[name]:
        print("DIFF", name); print("  twin    ", twin[name]); print("  composed", comp[name])
print("order twin    ", list(twin)); print("order composed", [gate.renamed(n) for n in docs["composed"]])

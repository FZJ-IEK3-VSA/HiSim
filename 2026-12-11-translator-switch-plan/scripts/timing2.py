import time, sys
from pathlib import Path
sys.path.insert(0, ".")
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.renovisor.economics import RealizedTwin
p = Path("energy_systems/household_gas_building_sizer.composed.energy_system.yaml")
model = load_energy_system(p)
resolver = AssemblyResolver.default()
expand_imports(model, resolver)
N = 10
t = time.perf_counter()
for _ in range(N): flat, rec = expand_imports(model, resolver)
te = (time.perf_counter() - t) / N
t = time.perf_counter()
for _ in range(N): RealizedTwin.of(flat)
tr = (time.perf_counter() - t) / N
t = time.perf_counter()
for _ in range(N): load_energy_system(p)
tl = (time.perf_counter() - t) / N
print(f"load {1000*tl:.0f} ms, expand_imports (warm resolver) {1000*te:.0f} ms, RealizedTwin.of(flat) {1000*tr:.0f} ms")
t = time.perf_counter()
for _ in range(N): expand_imports(model)
print(f"expand_imports with a fresh default resolver {1000*(time.perf_counter()-t)/N:.0f} ms")

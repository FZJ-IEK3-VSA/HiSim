import time, sys
from pathlib import Path
sys.path.insert(0, ".")
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.renovisor.economics import RealizedTwin
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
for f in ("household_gas_building_sizer.composed.energy_system.yaml", "household_gas_building_sizer.energy_system.yaml"):
    p = Path("energy_systems") / f
    t = time.perf_counter()
    for _ in range(5):
        model = load_energy_system(p)
        flat, _ = expand_imports(model)
        RealizedTwin.of(flat)
    t1 = (time.perf_counter() - t) / 5
    t = time.perf_counter()
    build_energy_system(p, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900))
    t2 = time.perf_counter() - t
    t = time.perf_counter()
    build_energy_system(p, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900))
    t3 = time.perf_counter() - t
    print(f"{f}: expand+size {1000*t1:.0f} ms; build {t2:.2f} s first, {t3:.2f} s second")

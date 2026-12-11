"""Weather-limited ceiling of the collector yield: the flat-plate curve of the preset (eta_0 0.78, a_1 3.2, a_2 0.015)
run every step at a fixed inlet temperature, the plane irradiance and outside air of a run, with a 5 K inlet-to-mean
difference, positive heat only. Usage: ceiling.py <label> <area_m2>."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

frame = pd.read_pickle(Path("WORK_DIR/stratified-solar-94/results") / sys.argv[1] / "columns.pkl")
area_m2 = float(sys.argv[2])
irradiance_w_per_m2 = frame["SolarThermalSystem - SolarPowerOnCollector [Irradiance - W]"].to_numpy() / area_m2
air_degc = frame["Weather - TemperatureOutside [Temperature - °C]"].to_numpy()
hours_per_step = (frame.index[1] - frame.index[0]).total_seconds() / 3600.0
print(f"plane irradiance {irradiance_w_per_m2.sum() * hours_per_step / 1000:.0f} kWh/(m2 a)")
for inlet_degc in (15.0, 30.0, 45.0, 60.0):
    delta_k = inlet_degc + 5.0 - air_degc
    with np.errstate(divide="ignore", invalid="ignore"):
        eta = np.where(irradiance_w_per_m2 > 0, 0.78 - 3.2 * delta_k / irradiance_w_per_m2 - 0.015 * delta_k**2 / irradiance_w_per_m2, 0.0)
    heat_w_per_m2 = np.clip(eta, 0.0, None) * irradiance_w_per_m2
    print(f"inlet {inlet_degc:.0f} degC: {heat_w_per_m2.sum() * hours_per_step / 1000:.0f} kWh/(m2 a)")

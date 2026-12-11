"""Run HiSim's own weather producer on a Dublin file and compare its output with the file."""
import sys
import numpy as np, pandas as pd
from hisim.components.weather.calculation import WeatherSeriesInputs, produce_weather_series, WeatherDataSourceEnum, WeatherSourceFiles
path = sys.argv[1]
inp = WeatherSeriesInputs(data_source=WeatherDataSourceEnum.NSRDB_15MIN, source_content_hash=WeatherSourceFiles.content_hash(WeatherDataSourceEnum.NSRDB_15MIN, path),
                          year=2019, seconds_per_timestep=int(sys.argv[2]), latitude_in_degrees=53.37, longitude_in_degrees=-6.26, source_path=path)
f = produce_weather_series(inp)
dt_h = int(sys.argv[2]) / 3600
print("rows", len(f), "first label", f.index[0], "last", f.index[-1])
print("columns", list(f.columns))
gcol = [c for c in f.columns if "GHI" in c or "global" in c.lower()][0]
for c in f.columns:
    if any(k in c for k in ("GHI", "DNI", "DHI")) and "extra" not in c.lower():
        print(c, "kWh/m2a", round(f[c].sum() * dt_h / 1000, 1))
tcol = "t_out"
print("T mean", round(f[tcol].mean(), 2))
alt = [c for c in f.columns if "altitude" in c.lower()][0]
g = f[gcol].values; a = f[alt].values
print("GHI>0 while sun altitude < -1 deg (Wh/m2):", round(g[(a < -1)].sum() * dt_h, 1))
# clear-day symmetry: hour angle sign split, using azimuth (east < 180 < west)
az = f[[c for c in f.columns if "azimuth" in c.lower()][0]].values
print("GHI share with sun east of south (azimuth<180):", round(g[az < 180].sum() / g.sum(), 3))

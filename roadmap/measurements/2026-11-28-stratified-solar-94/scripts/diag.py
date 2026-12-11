"""Time-series evidence of what limits the stratified runs. Usage: diag.py <label>."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

frame = pd.read_pickle(Path("WORK_DIR/stratified-solar-94/results") / sys.argv[1] / "columns.pkl")
kwh = (frame.index[1] - frame.index[0]).total_seconds() / 3600 / 1000
d = "DHWStorage - "
backup = frame[d + "ThermalPowerFromHeatGenerator [Heating - W]"]
coll = frame[d + "ThermalPowerFromSecondaryHeatGenerator [Heating - W]"]
lower = frame[d + "LowerSensorWaterTemperatureAtStartOfStepInCelsius [Temperature - °C]"]
sun = frame["SolarThermalSystem - SolarPowerOnCollector [Irradiance - W]"]
summer = (frame.index.month >= 5) & (frame.index.month <= 8)
hour = frame.index.hour
print("summer backup heat by hour of day (kWh, May-Aug):")
print((backup[summer].groupby(hour[summer]).sum() * kwh).round(0).astype(int).to_dict())
print("summer collector heat by hour of day (kWh, May-Aug):")
print((coll[summer].groupby(hour[summer]).sum() * kwh).round(0).astype(int).to_dict())
# Per summer day: backup heat before the collector's first running step, after it; did the cylinder reach the cap?
day = frame.index.normalize()
pre = after = cap_days_backup = 0.0
cap_days = 0
days = 0
for date, idx in frame[summer].groupby(day[summer]).groups.items():
    b = backup.loc[idx]
    c = coll.loc[idx]
    days += 1
    running = c[c > 0]
    if len(running):
        first = running.index[0]
        pre += b[b.index < first].sum() * kwh
        after += b[b.index >= first].sum() * kwh
    else:
        pre += b.sum() * kwh
    if (lower.loc[idx] >= 77.0).any():
        cap_days += 1
        cap_days_backup += b.sum() * kwh
print(f"summer days {days}: backup before the collector's first run {pre:.0f} kWh, after it {after:.0f} kWh")
print(f"summer days on which the lower pocket reached 77 degC: {cap_days}, backup heat on those days {cap_days_backup:.0f} kWh")
# Whole year: heat into the cylinder per irradiance class of the day.
daily_sun = sun.groupby(day).sum() * kwh
daily_coll = coll.groupby(day).sum() * kwh
daily_b = backup.groupby(day).sum() * kwh
bins = pd.cut(daily_sun / float(sys.argv[2]), [0, 1, 2, 3, 4, 5, 6, 9])
print("days by plane irradiance kWh/(m2 d): count, collector kWh, backup kWh, share")
for interval, group in daily_coll.groupby(bins, observed=False):
    if len(group):
        cs, bs = group.sum(), daily_b[group.index].sum()
        print(f"  {interval}: {len(group)} d, collector {cs:.0f}, backup {bs:.0f}, share {cs / (cs + bs):.2f}")

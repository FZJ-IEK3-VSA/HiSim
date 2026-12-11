"""Build alternative Dublin weather files in HiSim's NSRDB_15MIN format.

Variants (all 35040 quarter hours of 2019, UTC, the shipped file's two header rows kept):
  sarah3irr_2019: shipped NSRDB 2019 file, GHI/DNI/DHI replaced by PVGIS-SARAH3 2019 (horizontal).
  pvgis_2019:     as sarah3irr_2019, plus Temperature and Wind Speed from PVGIS's ERA5 2019.
  pvgis_tmy:      PVGIS 5.3 TMY (SARAH3 + ERA5, 2005-2023) for every column, laid onto 2019 by position.
Hourly PVGIS samples are treated as instantaneous at their stamp (HH:11 for SARAH; TMY stamps +0.1848 h,
the API's irradiance_time_offset) and linearly interpolated to the quarter hours. Beam is interpolated
on the horizontal and DNI = beam_horizontal / cos(zenith) with the zenith clamped at 87 deg, as HiSim does.
"""
import json, sys
import numpy as np, pandas as pd, pvlib

SHIPPED, DL, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
LAT, LON = 53.37, -6.26
header = open(SHIPPED, encoding="utf-8").read().splitlines()[:2]
base = pd.read_csv(SHIPPED, skiprows=[0, 1])
idx = pd.date_range("2019-01-01 00:00", periods=35040, freq="900s", tz="UTC")
zen = pvlib.solarposition.get_solarposition(idx, LAT, LON)["apparent_zenith"].values
cosz = np.cos(np.radians(np.minimum(zen, 87.0)))
up = zen < 90.0
t_q = idx.asi8 / 1e9


def interp(times, values):
    return np.interp(t_q, times.asi8 / 1e9, values)


def irr_from(times, beam_h, diff_h):
    bh = np.where(up, np.maximum(interp(times, beam_h), 0), 0)
    dh = np.where(up, np.maximum(interp(times, diff_h), 0), 0)
    dni = bh / cosz
    return dh + bh, dni, dh  # GHI, DNI, DHI


def write(df, name):
    path = f"{OUT}/{name}.csv"
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(header) + "\n")
        df.to_csv(f, index=False, float_format="%.2f")
    print(name, "GHI", round(df.GHI.sum() / 4000, 1), "DNI", round(df.DNI.sum() / 4000, 1), "DHI", round(df.DHI.sum() / 4000, 1),
          "T", round(df.Temperature.mean(), 2), "wind", round(df["Wind Speed"].mean(), 2))


s = pd.DataFrame(json.load(open(f"{DL}/series_sarah3_1719.json"))["outputs"]["hourly"])
s["time"] = pd.to_datetime(s["time"], format="%Y%m%d:%H%M", utc=True)
s = s[(s.time >= "2018-12-31 22:00") & (s.time <= "2020-01-01 02:00")]
ghi, dni, dhi = irr_from(pd.DatetimeIndex(s.time), s["Gb(i)"].values, s["Gd(i)"].values)
v1 = base.copy(); v1["GHI"], v1["DNI"], v1["DHI"] = ghi, dni, dhi
write(v1, "sarah3irr_2019")
v3 = v1.copy()
v3["Temperature"] = interp(pd.DatetimeIndex(s.time), s["T2m"].values)
v3["Wind Speed"] = interp(pd.DatetimeIndex(s.time), s["WS10m"].values)
write(v3, "pvgis_2019")

t = pd.DataFrame(json.load(open(f"{DL}/tmy_v53.json"))["outputs"]["tmy_hourly"])
assert len(t) == 8760
times = pd.date_range("2019-01-01 00:00", periods=8760, freq="h", tz="UTC")
times_irr = times + pd.Timedelta(hours=0.1848)
zen_h = pvlib.solarposition.get_solarposition(times_irr, LAT, LON)["apparent_zenith"].values
beam_h = t["Gb(n)"].values * np.cos(np.radians(np.minimum(zen_h, 90.0)))
ghi, dni, dhi = irr_from(times_irr, beam_h, t["Gd(h)"].values)
v2 = base.copy()
v2["GHI"], v2["DNI"], v2["DHI"] = ghi, dni, dhi
v2["Temperature"] = interp(times, t["T2m"].values)
v2["Wind Speed"] = interp(times, t["WS10m"].values)
wd = np.radians(t["WD10m"].values)
v2["Wind Direction"] = (np.degrees(np.arctan2(interp(times, np.sin(wd)), interp(times, np.cos(wd)))) % 360).round(0)
v2["Pressure"] = interp(times, t["SP"].values / 100.0)
v2["Relative Humidity"] = np.clip(interp(times, t["RH"].values), 0, 100)
write(v2, "pvgis_tmy")

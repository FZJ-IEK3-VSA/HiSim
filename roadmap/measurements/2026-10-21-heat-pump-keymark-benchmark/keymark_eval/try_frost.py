"""Frosting climatology of the DWD test reference years against the EN 14511 test humidities.

For each of the 15 TRY 2015 regions: heating-season hours by outdoor band, their mean relative humidity, and the
EnergyPlus demand-defrost multipliers (Miller/ORNL correlations as in the EnergyPlus Engineering Reference, coil
temperature 0.82*T - 8.589 degC, delta_omega = omega_out - omega_sat(coil), defrost only below 5 degC outdoor),
compared with the same multipliers at the EN 14511 test conditions (A2: dry bulb 2 / wet bulb 1 degC; A-7: -7 / -8).
Prints the heat-weighted seasonal COP multiplier relative to "always at test humidity" -- the part of defrost a
Keymark-calibrated curve does not already contain.
Usage: python try_frost.py <data_processed dir>
"""
import glob
import math
import os
import sys

import numpy as np
import pandas as pd

P = 101325.0


def p_sat(t):
    """Saturation pressure over water (t>=0) or ice (t<0), Pa (Magnus / Sonntag form)."""
    if t >= 0:
        return 611.2 * math.exp(17.62 * t / (243.12 + t))
    return 611.2 * math.exp(22.46 * t / (272.62 + t))


def omega_from_rh(t, rh):
    pv = rh / 100.0 * p_sat(t)
    return 0.622 * pv / (P - pv)


def omega_from_wetbulb(tdb, twb):
    """Psychrometric equation (ASHRAE), with ice below 0 degC wet bulb."""
    ws = 0.622 * p_sat(twb) / (P - p_sat(twb))
    if twb >= 0:
        return ((2501 - 2.326 * twb) * ws - 1.006 * (tdb - twb)) / (2501 + 1.86 * tdb - 4.186 * twb)
    return ((2830 - 0.24 * twb) * ws - 1.006 * (tdb - twb)) / (2830 + 1.86 * tdb - 2.1 * twb)


def demand_defrost(tdb, omega, t_max=5.0):
    """EnergyPlus demand (on-demand) reverse-cycle defrost: fractional time, capacity and input multipliers."""
    if tdb > t_max:
        return 0.0, 1.0, 1.0
    t_coil = 0.82 * tdb - 8.589
    d_omega = max(1.0e-6, omega - 0.622 * p_sat(t_coil) / (P - p_sat(t_coil)))
    frac = 1.0 / (1.0 + 0.01446 / d_omega)
    return frac, 0.875 * (1 - frac), 0.954 * (1 - frac)


def rh_of(tdb, omega):
    pv = omega * P / (0.622 + omega)
    return 100 * pv / p_sat(tdb)


def main():
    for label, tdb, twb in (("A2 test (wb 1)", 2, 1), ("A-7 test (wb -8)", -7, -8), ("A7 test (wb 6)", 7, 6)):
        w = omega_from_wetbulb(tdb, twb)
        f, cap, inp = demand_defrost(tdb, w)
        print(f"{label}: RH {rh_of(tdb, w):.0f} %, omega {w*1000:.2f} g/kg, defrost time {f*100:.1f} %, "
              f"capacity x{cap:.3f}, input x{inp:.3f}, COP x{cap/inp:.3f}")
    rows = []
    for path in sorted(glob.glob(os.path.join(sys.argv[1], "*.dat"))):
        with open(path, encoding="latin-1") as h:
            lines = h.readlines()
        start = next(i for i, l in enumerate(lines) if l.split()[:3] == ["RW", "HW", "MM"])
        df = pd.read_csv(path, sep=r"\s+", skiprows=start, encoding="latin-1")
        df = df[pd.to_numeric(df["t"], errors="coerce").notna()].astype(float)
        place = lines[0].split(":", 1)[1].strip()
        heat = df[df["t"] < 15]
        weights = (15 - heat["t"]).to_numpy()  # degree-hour weight as a heat proxy
        rel, share_band, rh_band = [], 0.0, []
        for (t, rh, x), wgt in zip(heat[["t", "RF", "x"]].to_numpy(), weights):
            omega = x / 1000.0
            f, cap, inp = demand_defrost(t, omega)
            # same temperature at the test humidity: interpolate the test RH between A-7 (wb -8) and A2 (wb 1)
            rh_test = np.interp(t, [-7, 2], [rh_of(-7, omega_from_wetbulb(-7, -8)), rh_of(2, omega_from_wetbulb(2, 1))])
            f0, cap0, inp0 = demand_defrost(t, omega_from_rh(t, rh_test))
            rel.append((cap / inp) / (cap0 / inp0))
            if -5 <= t <= 5:
                rh_band.append(rh)
        rel = np.array(rel)
        band = (heat["t"] >= -5) & (heat["t"] <= 5)
        seasonal = np.sum(weights * rel) / np.sum(weights)
        f_all = np.sum(weights * np.array([demand_defrost(t, x / 1000)[0] for t, x in heat[["t", "x"]].to_numpy()])) / np.sum(weights)
        rows.append((place, band.sum(), np.mean(rh_band), f_all * 100, (seasonal - 1) * 100))
    print("\nregion, hours -5..+5 degC, mean RH there, heat-weighted defrost time %, seasonal COP change vs test humidity %")
    for r in rows:
        print(f"  {r[0]:24s} {r[1]:5d} h  RH {r[2]:4.1f} %  defrost {r[3]:4.1f} %  COP {r[4]:+5.1f} %")


if __name__ == "__main__":
    main()

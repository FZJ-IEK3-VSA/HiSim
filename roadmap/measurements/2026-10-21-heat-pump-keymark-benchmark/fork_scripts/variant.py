"""Reverse-cycle defrost on the EnergyPlus demand-defrost time fraction, without E+'s constant frosted-coil derates.

During the defrost time fraction f the unit delivers no heat and draws r * Q_full from the water circuit while the
compressor keeps its power: COP_mult = (1 - f - r*f), capacity_mult = (1 - f - r*f). Season figures heat-weighted.
"""
import sys
import numpy as np
from defrost_eval import read_try, w_sat, w_from_rh, rh_from_wetbulb


def frac(t, w, p=101325.0, t_max=5.0, approach=None):
    t = np.asarray(t, float)
    t_coil = 0.82 * t - 8.589 if approach is None else t - approach
    dw = np.maximum(1e-9, w - w_sat(t_coil, p))
    f = 1.0 / (1.0 + 0.01446 / dw)
    return np.where((t < t_max) & (t_coil < 0), f, 0.0)


for r in (0.0, 0.3):
    print(f"-- draw r={r}")
    for tdb, twb in ((2, 1), (-7, -8)):
        rh, w = rh_from_wetbulb(tdb, twb)
        f = float(frac(tdb, w)); print(f"   A{tdb}/RH{rh:.0f}: f {f:.3f} COPx {1-f-r*f:.3f}")
    for t in (-10, -5, 0, 2, 4):
        print("   T", t, " ".join(f"RH{rh}:{1 - (1 + r) * float(frac(t, w_from_rh(t, rh))):.3f}" for rh in (60, 75, 85, 95)))
    for path in sys.argv[1:]:
        t, rh, x, p = read_try(path)
        f = frac(t, x, p); m = 1 - (1 + r) * f
        dh = np.maximum(0, 15 - t)
        name = open(path, encoding="latin-1").readline().split(":")[-1].strip()
        print(f"   {name:12s} season extra electricity {np.sum(dh / m) / np.sum(dh) * 100 - 100:4.1f}%  defrost heat share {np.sum(dh * (1+r) * f) / np.sum(dh) * 100:4.1f}%")

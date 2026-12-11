"""Two follow-up checks on results.json.

1. Cycling: refit the pooled Carnot shape only on points where the unit does not cycle (CR >= 0.95, plus the full-load
   EN 14511 points), then score the cycling points with and without the EN 14825 Cdh factor.
2. Hot water: the EN 16147 COP_DHW against the model COP at A7 and an outlet of T_ref + 5 K (end of charge) and
   against the certified EN 14511 A7/W55 COP of the same unit.
3. Inverter part-load benefit: certified COP at A7/W36 pl over A7/W35 full, binned by CR.
"""
import json
import sys

import numpy as np
from scipy.optimize import least_squares

K = 273.15
PTS = {"A-7/W34 pl": (-7, 34), "A2/W30 pl": (2, 30), "A7/W27 pl": (7, 27), "A12/W24 pl": (12, 24),
       "A-7/W52 pl": (-7, 52), "A2/W42 pl": (2, 42), "A7/W36 pl": (7, 36), "A12/W30 pl": (12, 30),
       "A7/W35 full": (7, 35), "A7/W55 full": (7, 55)}

d = json.load(open(sys.argv[1]))
params = d["params"]["carnot"]


def carnot(eta, dd, src, out):
    return eta * (out + K) / np.maximum(out - src + dd, 1.0)


for g, name in ((1, "air/water"), (2, "brine/water")):
    eta0, d0 = params[str(g)]
    us = [u for u in d["units"] if u["group"] == g]
    rows = []  # (src, out, cert, cr, cdfactor, label)
    for u in us:
        for lab, e in u["carnot_raw"].items():
            amb, out = PTS[lab]
            src = amb if g == 1 else 0.0
            cert = carnot(eta0, d0, src, out) / (1 + e)
            f, cr = u["cyc"].get(lab, (1.0, 1.0))
            rows.append((src, out, cert, 1.0 if cr is None else cr, f, lab))
    a = np.array([r[:5] for r in rows], dtype=float)
    labels = np.array([r[5] for r in rows])
    steady = a[:, 3] >= 0.95
    fit = least_squares(lambda p: carnot(p[0], p[1], a[steady, 0], a[steady, 1]) / a[steady, 2] - 1, x0=(0.45, 4.0)).x
    print(f"\n== {name}: Carnot fitted on non-cycling points only (n={steady.sum()}): eta {fit[0]:.3f}, d {fit[1]:.2f} K"
          f"  (pooled on all: eta {eta0:.3f}, d {d0:.2f})")
    for lab in PTS:
        m = (labels == lab) & ~steady
        if m.sum() < 10:
            continue
        model = carnot(fit[0], fit[1], a[m, 0], a[m, 1])
        e0 = model / a[m, 2] - 1
        e1 = model * a[m, 4] / a[m, 2] - 1
        print(f"  {lab:12s} cycling n={m.sum():4d} CR~{np.median(a[m,3]):.2f} Cd-factor~{np.median(a[m,4]):.3f}:"
              f" no penalty {np.median(e0)*100:+4.0f}% ({np.mean(np.abs(e0))*100:4.1f}%)"
              f"  EN14825 Cdh {np.median(e1)*100:+4.0f}% ({np.mean(np.abs(e1))*100:4.1f}%)")
    # hot water
    dh = []
    for u in us:
        if "dhw" in u and "A7/W55 full" in u["carnot_raw"]:
            cert55 = carnot(eta0, d0, 7 if g == 1 else 0, 55) / (1 + u["carnot_raw"]["A7/W55 full"])
            src = 7 if g == 1 else 0
            tref = u["dhw"]["t_ref"]
            m_end = carnot(eta0, d0, src, tref + 5) / (1 + 0)  # raw pooled shape
            dh.append((u["dhw"]["cert"], cert55, m_end, tref))
    if dh:
        x = np.array(dh)
        print(f"  hot water ({len(x)} units): EN16147 COP_DHW median {np.median(x[:,0]):.2f}; EN14511 A7/W55 of the same "
              f"units {np.median(x[:,1]):.2f} (ratio {np.median(x[:,0]/x[:,1]):.2f});"
              f" pooled Carnot at A7/W(Tref+5) {np.median(x[:,2]):.2f} -> error {np.median(x[:,2]/x[:,0]-1)*100:+.0f}%"
              f" (mean|.| {np.mean(np.abs(x[:,2]/x[:,0]-1))*100:.0f}%)")
    # inverter part-load benefit at A7
    pb = []
    for u in us:
        r = u["carnot_raw"]
        if "A7/W36 pl" in r and "A7/W35 full" in r:
            c_pl = carnot(eta0, d0, 7 if g == 1 else 0, 36) / (1 + r["A7/W36 pl"])
            c_fu = carnot(eta0, d0, 7 if g == 1 else 0, 35) / (1 + r["A7/W35 full"])
            pb.append((u["cyc"]["A7/W36 pl"][1] or 1.0, c_pl / c_fu))
    pb = np.array(pb)
    for lo, hi in ((0, 0.5), (0.5, 0.95), (0.95, 1.01)):
        m = (pb[:, 0] >= lo) & (pb[:, 0] < hi)
        if m.sum():
            print(f"  COP A7/W36 pl over A7/W35 full, CR {lo:.2f}-{hi:.2f}: n={m.sum()} median {np.median(pb[m,1]):.3f}")

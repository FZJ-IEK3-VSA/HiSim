"""Tabulate eval_models.py results: median bias and mean |error| per point and model, per group."""
import json
import sys

import numpy as np

POINTS = ["A-7/W34 pl", "A2/W30 pl", "A7/W27 pl", "A12/W24 pl", "A-7/W52 pl", "A2/W42 pl", "A7/W36 pl",
          "A12/W30 pl", "A7/W35 full", "A7/W55 full"]
MODELS = ["hplib_cal", "carnot_raw", "carnot_cal", "carnot_scop", "carnot0_raw", "carnot0_cal", "w2h_raw", "w2h_cal",
          "staf_raw", "staf_cal"]

d = json.load(open(sys.argv[1]))
units = d["units"]
for g, gname in ((1, "air/water"), (2, "brine/water")):
    us = [u for u in units if u["group"] == g]
    print(f"\n== {gname}: {len(us)} units; carnot_scop solved for {sum('carnot_scop' in u for u in us)}")
    print(f"{'point':12s}" + "".join(f"{m:>16s}" for m in MODELS))
    tot = {m: [] for m in MODELS}
    for p in POINTS:
        line = f"{p:12s}"
        for m in MODELS:
            e = np.array([u[m][p] for u in us if m in u and p in u[m]])
            tot[m].extend(np.abs(e))
            line += f"   {np.median(e)*100:+4.0f}% {np.mean(np.abs(e))*100:4.1f}%" if len(e) else " " * 16
        print(line)
    print(f"{'MAE all':12s}" + "".join(f"{np.mean(tot[m])*100:15.1f}%" for m in MODELS))
    # cycling factor on part-load points
    print("  with EN 14825 Cdh cycling factor on pl points (units/points where CR<1):")
    for m in ("hplib_cal", "carnot_cal", "carnot_scop"):
        for p in POINTS[:8]:
            rows = [(u[m][p], u["cyc"][p][0], u["cyc"][p][1]) for u in us if m in u and p in u[m] and p in u["cyc"]
                    and u["cyc"][p][1] is not None and u["cyc"][p][1] < 0.98]
            if len(rows) < 10:
                continue
            e = np.array([r[0] for r in rows])
            ec = np.array([(1 + r[0]) * r[1] - 1 for r in rows])
            cr = np.median([r[2] for r in rows])
            print(f"    {m:12s} {p:12s} n={len(rows):4d} CR~{cr:.2f}  without {np.median(e)*100:+4.0f}% "
                  f"({np.mean(np.abs(e))*100:4.1f}%)  with Cd {np.median(ec)*100:+4.0f}% ({np.mean(np.abs(ec))*100:4.1f}%)")
    sc = np.array([u["carnot_scop_params"] for u in us if "carnot_scop_params" in u])
    if len(sc):
        print("  carnot_scop per-unit eta: median %.3f IQR %.3f-%.3f; d: median %.1f IQR %.1f-%.1f" % (
            np.median(sc[:, 0]), *np.percentile(sc[:, 0], [25, 75]), np.median(sc[:, 1]), *np.percentile(sc[:, 1], [25, 75])))
    dh = [u["dhw"] for u in us if "dhw" in u]
    if dh:
        print(f"  EN 16147 COP_DHW ({len(dh)} units, cert median {np.median([x['cert'] for x in dh]):.2f}, "
              f"T_ref median {np.median([x['t_ref'] for x in dh]):.0f}): model at A7 harmonic mean over outlet 25..T_ref+5:")
        for k in ("hplib_cal_proxy", "carnot_cal", "carnot_scop", "w2h_cal"):
            e = np.array([x[k] / x["cert"] - 1 for x in dh if k in x])
            if len(e):
                print(f"    {k:16s} median {np.median(e)*100:+4.0f}%  mean|.| {np.mean(np.abs(e))*100:4.1f}%")
    cap = [u["cap"] for u in us if "cap" in u]
    if cap:
        r = np.array([c["hplib"] / c["cert"] - 1 for c in cap])
        print(f"  capacity at Tbiv (W55 line) / EN14511 A7W55: n={len(cap)} cert median {np.median([c['cert'] for c in cap]):.2f}"
              f" hplib {np.median([c['hplib'] for c in cap]):.2f}  hplib error median {np.median(r)*100:+.0f}% IQR "
              f"{np.percentile(r,25)*100:+.0f}..{np.percentile(r,75)*100:+.0f}%")

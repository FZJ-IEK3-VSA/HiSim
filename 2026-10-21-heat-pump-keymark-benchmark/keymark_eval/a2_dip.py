"""Is there a defrost dip at A2 in the Keymark data?  Per unit: Carnot efficiency eta = COP*(T_out-T_src+d)/T_out
at A-7, A2, A7 of each EN 14825 line; the dip is eta(A2) relative to the straight line between eta(A-7) and eta(A7)
at T = 2.  Air units against brine units (whose source is fixed at 0 degC, so no frost) as the control.
Usage: python a2_dip.py results.json"""
import json, sys
import numpy as np
K = 273.15
PTS = {"A-7/W34 pl": (-7, 34), "A2/W30 pl": (2, 30), "A7/W27 pl": (7, 27),
       "A-7/W52 pl": (-7, 52), "A2/W42 pl": (2, 42), "A7/W36 pl": (7, 36)}
d = json.load(open(sys.argv[1]))
par = d["params"]["carnot"]
for dd in (0.0, 4.45, 10.0):
    print(f"offset d = {dd} K")
    for g, name in ((1, "air"), (2, "brine")):
        eta0, d0 = par[str(g)]
        for line in (("A-7/W34 pl", "A2/W30 pl", "A7/W27 pl"), ("A-7/W52 pl", "A2/W42 pl", "A7/W36 pl")):
            dips = []
            for u in d["units"]:
                if u["group"] != g or not all(p in u["carnot_raw"] for p in line):
                    continue
                etas = []
                for p in line:
                    amb, out = PTS[p]; src = amb if g == 1 else 0.0
                    model = eta0 * (out + K) / max(out - src + d0, 1.0)
                    cop = model / (1 + u["carnot_raw"][p])
                    etas.append(cop * (out - src + dd) / (out + K))
                line_val = etas[0] + (etas[2] - etas[0]) * (2 - -7) / (7 - -7)
                dips.append(etas[1] / line_val - 1)
            dips = np.array(dips)
            print(f"  {name:5s} {line[1]:10s}: n={len(dips):4d} median dip {np.median(dips)*100:+5.1f} %  IQR {np.percentile(dips,25)*100:+5.1f}..{np.percentile(dips,75)*100:+5.1f} %  share<-3% {np.mean(dips<-0.03)*100:4.0f} %")

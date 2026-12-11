"""Score published closed-form COP regressions (raw, no calibration) against the x2mu Keymark set, per point."""
import json, sys
import numpy as np
data = json.load(open(sys.argv[1]))
PTS = {"A-7/W34 pl": (-7, 34), "A2/W30 pl": (2, 30), "A7/W27 pl": (7, 27), "A12/W24 pl": (12, 24), "A-7/W52 pl": (-7, 52),
       "A2/W42 pl": (2, 42), "A7/W36 pl": (7, 36), "A12/W30 pl": (12, 30), "A7/W35 full": (7, 35), "A7/W55 full": (7, 55)}
MODELS = {
    "when2heat raw": lambda s, o: 6.08 - 0.0941 * max(o - s, 15) + 0.000464 * max(o - s, 15) ** 2,
    "when2heat x0.85": lambda s, o: 0.85 * (6.08 - 0.0941 * max(o - s, 15) + 0.000464 * max(o - s, 15) ** 2),
    "Staffell ASHP": lambda s, o: 6.81 - 0.121 * (o - s) + 0.000630 * (o - s) ** 2,
    "oemof eta0.4": lambda s, o: 0.4 * (o + 273.15) / (o - s),
    "x2mu Carnot": lambda s, o: 0.451 * (o + 273.15) / (o - s + 4.45),
    "EN15316 d=19K eta.?": None,
}
units = [v for v in data.values() if v.get("group") == 1 and "points" in v]
print(len(units), "air/water units")
# fit eta for EN 15316-4-2 style Carnot with refrigerant approaches 4 K (water) + 15 K (air): COP = eta*(To+4+273.15)/((To+4)-(Ts-15))
xs, ys = [], []
for v in units:
    for k, (s, o) in PTS.items():
        if k in v["points"]:
            xs.append((s, o)); ys.append(v["points"][k]["cert"])
xs, ys = np.array(xs, float), np.array(ys)
carn = (xs[:, 1] + 4 + 273.15) / (xs[:, 1] + 4 - (xs[:, 0] - 15))
eta = np.exp(np.median(np.log(ys / carn)))
MODELS["EN15316 d=19K eta.?"] = lambda s, o, e=eta: e * (o + 4 + 273.15) / (o + 4 - (s - 15))
print(f"EN 15316-4-2-style exergetic efficiency (median fit, approaches 4 K + 15 K): {eta:.3f}")
print(f"{'point':12s}" + "".join(f"{m:>20s}" for m in MODELS))
allerr = {m: [] for m in MODELS}
for k, (s, o) in PTS.items():
    line = f"{k:12s}"
    for m, f in MODELS.items():
        e = np.array([f(s, o) / v["points"][k]["cert"] - 1 for v in units if k in v["points"]])
        allerr[m].extend(np.abs(e))
        line += f"  {np.median(e)*100:+5.0f}% {np.mean(np.abs(e))*100:4.0f}%  "
    print(line)
print("overall MAE " + "".join(f"{np.mean(allerr[m])*100:19.1f}%" for m in MODELS))

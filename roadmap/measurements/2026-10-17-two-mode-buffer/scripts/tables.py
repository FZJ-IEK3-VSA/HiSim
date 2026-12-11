"""M4 tables: M4 against M4 at 60 s, beside M2 (against M2 at 60 s) and S (against S at 60 s)."""
import json, pathlib, gzip
import numpy as np, pandas as pd
A = pathlib.Path("WORK_DIR")
SRC = {"M4": A / "m4-runs/runs", "M2": A / "m2-runs/runs", "M2k1000": A / "m2-runs/runs", "S": A / "buffermodels-runs/runs"}
def load(variant, twin, dt):
    w = SRC[variant] / f"{variant}_{twin}_{dt}"
    f = w / "result.json"
    if not f.exists():
        return None
    d = json.loads(f.read_text().strip().splitlines()[-1])
    p = w / "passes.npy"
    if p.exists():
        pa = np.load(p); d["_gt100"] = int((pa > 100).sum()); d["_ge10"] = int((pa >= 10).sum())
    if "buffer_mean_T" not in d:
        for name in ("key_columns.csv.gz", "key_columns_hourly.csv.gz"):
            if (w / name).exists():
                fr = pd.read_csv(w / name, index_col=0)
                col = [c for c in fr.columns if c.startswith("SimpleHotWaterStorage - WaterMeanTemperatureInStorage")]
                d["buffer_mean_T"] = round(float(fr[col[0]].mean()), 2) if col else None
                break
    if d.get("status") == "ok" and d.get("sh_fuel_kwh"):
        d["sh_cop_seasonal"] = d["sh_booked_kwh"] / d["sh_fuel_kwh"]
    return d
def pct(x, r): return f"{100*(x/r-1):+.2f} %"
TW = {"household_heatpump_building_sizer": "heatpump_building_sizer", "household_heatpump_building_sizer_hp70": "heatpump_building_sizer_hp70", "household_gas_building_sizer": "gas_building_sizer"}
for twin, short in TW.items():
    refs = {v: load(v, short, 60) for v in ("M4", "M2", "S")}
    print(f"\n### {twin}")
    for v, r in refs.items():
        if r: print(f"ref {v} 60 s: delivered {r['sh_delivered_kwh']}, booked {r['sh_booked_kwh']}, SH {r['sh_fuel_kwh']}, DHW {r['dhw_fuel_kwh']}, dh {r['degree_hours_frame']}, unmet {r['dhw_unmet_kwh']}, bufT {r.get('buffer_mean_T')}, COP {r.get('sh_cop_seasonal')}")
    print("| Step | Variant | Status | Delivered | Booked | SH el./fuel | DHW el./fuel | Degree-h | Unmet DHW kWh | Residual kWh | Buffer mean °C | SH COP | Mean / max passes | >100 passes | Forced steps | Loop s |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for dt in (60, 900, 1800, 3600):
        for v in ("M4", "M2", "M2k1000", "S"):
            d = load(v, short, dt)
            if d is None: continue
            r = refs["M2" if v.startswith("M2") else v]
            if d["status"] == "ok":
                cells = [pct(d[k], r[k]) if r else "?" for k in ("sh_delivered_kwh", "sh_booked_kwh", "sh_fuel_kwh", "dhw_fuel_kwh")]
                cop = d.get("sh_cop_seasonal")
                cells += [f"{d['degree_hours_frame']}", f"{d['dhw_unmet_kwh']:.2f}", f"{d['buffer_residual_year_kwh']:.1e}", f"{d.get('buffer_mean_T')}", f"{cop:.2f}" if cop else "–"]
                st = "ok"
            else:
                cells = ["–"] * 9; st = f"abort {d.get('abort_time')}"
            print(f"| {dt} | {v} | {st} | " + " | ".join(cells) + f" | {d['mean_passes']:.1f} / {d['max_passes']} | {d.get('_gt100', d.get('steps_gt_100_passes', '?'))} | {d['forced_steps']} ({100*d['forced_steps']/d['steps']:.0f} %) | {d.get('loop_s')} |")

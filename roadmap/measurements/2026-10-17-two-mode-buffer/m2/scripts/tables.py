import json
def load(p):
    rows = {}
    for l in open(p):
        d = json.loads(l); rows[(d["variant"], d.get("patch"), d["twin"], d["dt"])] = d
    return rows
old = load("buffermodels-runs/years.jsonl"); new = load("m2-runs/years.jsonl")
allr = {**old, **new}
def pct(x, r): return f"{100*(x/r-1):+.2f} %"
for twin in ("household_heatpump_building_sizer", "household_heatpump_building_sizer_hp70", "household_gas_building_sizer"):
    ref = new[("M2", None, twin, 60)]; sref = old[("S", None, twin, 60)]
    print(f"\n### {twin}  ref M2 60 s: delivered {ref['sh_delivered_kwh']}, booked {ref['sh_booked_kwh']}, SH {ref['sh_fuel_kwh']}, DHW {ref['dhw_fuel_kwh']}, dh {ref['degree_hours_frame']}, unmet {ref['dhw_unmet_kwh']}")
    print("| Step | Variant | Status | Delivered | Booked | SH el./fuel | DHW el./fuel | Degree-h | Unmet DHW kWh | Residual kWh | Mean / max passes | ≥50 passes | Forced steps | Loop s |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for dt in (60, 300, 600, 900, 1800, 3600):
        for v, patch in (("M2", None), ("M", None), ("M", "window_margin_0.01K"), ("S", None), ("M3", None)):
            d = allr.get((v, patch, twin, dt))
            if d is None: continue
            lab = v + ("w" if patch else "")
            if d["status"] == "ok":
                r = sref if v == "S" else ref
                cells = [pct(d[k], r[k]) for k in ("sh_delivered_kwh", "sh_booked_kwh", "sh_fuel_kwh", "dhw_fuel_kwh")]
                cells += [f"{d['degree_hours_frame']}", f"{d['dhw_unmet_kwh']:.2f}", f"{d['buffer_residual_year_kwh']:.1e}"]
                st = "ok"
            else:
                cells = ["–"] * 7
                st = f"abort {d['abort_time']}"
            share = 100 * d["steps_ge_50_passes"] / d["steps"]
            print(f"| {dt} | {lab} | {st} | " + " | ".join(cells) + f" | {d['mean_passes']:.1f} / {d['max_passes']} | {d['steps_ge_50_passes']} ({share:.1f} %) | {d['forced_steps']} ({100*d['forced_steps']/d['steps']:.0f} %) | {d['loop_s']} |")
# M2 60 s vs S 60 s and old M 60 s
for twin in ("household_heatpump_building_sizer", "household_heatpump_building_sizer_hp70", "household_gas_building_sizer"):
    m2 = new[("M2", None, twin, 60)]; s = old[("S", None, twin, 60)]; m = old[("M", None, twin, 60)]
    print(twin, "M2_60 vs S_60:", [pct(m2[k], s[k]) for k in ("sh_delivered_kwh", "sh_booked_kwh", "sh_fuel_kwh", "dhw_fuel_kwh")], "dh", m2["degree_hours_frame"], s["degree_hours_frame"], "unmet", m2["dhw_unmet_kwh"], s["dhw_unmet_kwh"], "loop", m2["loop_s"], s["loop_s"], "M60 status", m["status"], m["loop_s"])
    print("  a_median", {dt: new[("M2", None, twin, dt)].get("a_median_firing") for dt in (60, 300, 600, 900, 1800) if ("M2", None, twin, dt) in new}, "bufT mean? max", {dt: new[("M2", None, twin, dt)].get("buffer_max_T") for dt in (60, 300, 600, 900, 1800)})

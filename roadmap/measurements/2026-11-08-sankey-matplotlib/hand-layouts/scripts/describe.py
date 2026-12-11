"""Print a run's overall Sankey graph compactly: components with class, then links by value."""
import json, os, sys
run = sys.argv[1]
p = os.path.join(run, "energy_sankey.json")
v = json.load(open(p))["overall"]
b = json.load(open(os.path.join(run, "balance_report.json")))
cls = {c["component"]: c["class"] for c in b["components"]}
print("verdict", b["verdict"], "| components:", ", ".join(f"{k}<{c}>" for k, c in cls.items()), "| meters:", [m["meter"] for m in b["meters"]])
n = v["nodes"]
for l in sorted(v["links"], key=lambda l: -l["value_kwh"]):
    s, t = n[l["source"]], n[l["target"]]
    if s["kind"] == "loss" and t["kind"] == "boundary":
        continue
    print(f"{l['value_kwh']:10.1f} {l['carrier'][:14]:14s} {s['name'][:34]:34s} -> {t['name'][:40]:40s} | {l['label']}")

"""Read wiring_all.json and print, per energy system, every water circuit as seen through the wiring.

A circuit is found from the water-temperature connections between two hydronic components (a supply or return
temperature one reads from the other). For each such pair it prints which flow outputs and flow inputs exist
between them, so the pump owner and whether the other end reads the flow can be read off.

Usage: circuits.py wiring_all.json
"""
import json, sys
from collections import defaultdict

HYDRONIC = ("GenericBoiler", "HeatDistribution", "SimpleHotWaterStorage", "SimpleDHWStorage", "DistrictHeating",
            "ElectricHeating", "MoreAdvancedHeatPumpHPLib", "SolarThermalSystem", "SimpleHeatSource")
d = json.load(open(sys.argv[1]))
summary = {}
for es, comps in d.items():
    name = es.split("/")[-1].replace(".energy_system.yaml", "")
    if "error" in comps:
        print(f"## {name}: BUILD ERROR\n{comps['error'][-600:]}\n")
        continue
    cls = {n: c["class"].split(".")[-1] for n, c in comps.items()}
    hyd = {n for n, k in cls.items() if k in HYDRONIC}
    if not hyd:
        continue
    print(f"## {name}")
    for n in sorted(hyd):
        cfg = {k: (v.split(".")[-1] if not v.replace(".","").isdigit() else v) for k, v in comps[n]["cfg"].items() if "position" in k or "mass_flow" in k or k in ("with_domestic_hot_water_preparation",)}
        print(f"  {n} [{cls[n]}] {cfg}")
    # flow outputs and their readers
    readers = defaultdict(list)
    for n in hyd:
        for i in comps[n]["inputs"]:
            if i["src"]:
                readers[i["src"]].append(f"{n}.{i['field']}")
    lines = []
    for n in sorted(hyd):
        for o in comps[n]["flow_outputs"]:
            r = readers.get(f"{n}.{o}", [])
            lines.append(f"    FLOW OUT {n}.{o} -> {r if r else 'NOBODY'}")
        for i in comps[n]["inputs"]:
            if "KG_PER_SEC" in i["unit"]:
                lines.append(f"    FLOW IN  {n}.{i['field']} (mandatory={i['mandatory']}) <- {i['src']}")
        for i in comps[n]["inputs"]:
            if "CELSIUS" in i["unit"] and i["src"] and i["src"].split(".")[0] in hyd and i["src"].split(".")[0] != n:
                lines.append(f"    TEMP IN  {n}.{i['field']} <- {i['src']}")
            elif "CELSIUS" in i["unit"] and not i["src"] and ("Water" in i["field"]):
                lines.append(f"    TEMP IN  {n}.{i['field']} (mandatory={i['mandatory']}) <- UNWIRED")
    print("\n".join(lines))
    print()

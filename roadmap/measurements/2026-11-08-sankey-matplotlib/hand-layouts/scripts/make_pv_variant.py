"""Derive the PV-electricity variant's layout from layout.yaml: no PV sub-diagram, lengths scaled."""
import sys, yaml
k = float(sys.argv[1])
src = yaml.safe_load(open("layout.yaml"))
c = src["canvas"]
c["kwh_per_unit"] = 4000
c["xlim"] = [round(v * k, 2) for v in c["xlim"]]
c["ylim"] = [round(v * k, 2) for v in c["ylim"]]
c["connector_radius"] = round(c["connector_radius"] * k, 2)
c["connector_overlap"] = 0.06 * k
for key in ("gap", "radius", "shoulder", "offset"):
    c["sankey"][key] = round(c["sankey"][key] * k, 3)
src["exclude_components"] = {"PVSystem": "drawn from its electricity output, as the renderer's overall view does since #1222; the sunlight split stays out"}
src["diagrams"] = [d for d in src["diagrams"] if d["id"] != "pv"]
for d in src["diagrams"]:
    d["trunklength"] = round(d["trunklength"] * k, 2)
    if "title_offset" in d:
        d["title_offset"] = [round(v * k, 2) for v in d["title_offset"]]
    if d.get("prior") == "pv":
        del d["prior"], d["connect"]
    for f in d["flows"]:
        f["pathlength"] = round(f["pathlength"] * k, 2)
        if "label" in f:
            f["label"] = [round(v * k, 2) for v in f["label"]]
        if f.get("on_bands"):
            f["on_bands"] = [b for b in f["on_bands"] if b != "pv"]
for con in src.get("connectors", []):
    lab = con.get("label", {})
    if "shift" in lab:
        lab["shift"] = [round(v * k, 2) for v in lab["shift"]]
src["title"] = src["title"] + ", from the PV electricity"
src["footnote"] = src["footnote"].replace("1 unit = 15 MWh", "1 unit = 4 MWh").replace("Each band", "The PV system enters as its electricity output (the sunlight split stays out). Each band")
head = "# Layout of the PV-electricity variant: derived from layout.yaml (lengths x%s, 1 unit = 4 MWh), then hand-tuned.\n# Same keys as layout.yaml; exclude_components drops a component's sub-diagram and keeps its links to\n# other components as boundary flows of those.\n\n" % k
open("layout_pv_electricity.yaml", "w").write(head + yaml.safe_dump(src, default_flow_style=None, sort_keys=False, width=220, allow_unicode=True))

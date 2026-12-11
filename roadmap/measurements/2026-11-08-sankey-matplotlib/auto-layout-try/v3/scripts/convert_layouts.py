"""Convert the prototype's hand layouts (layouts/<stem>.yaml + _style.yaml) to pin files tests/sankey_inputs/<stem>/pins.yaml."""
import sys
from pathlib import Path
import yaml

proto = Path("WORK_DIR/sankey-matplotlib-proto/layouts")
target = Path("WORKTREE/tests/sankey_inputs")
style = yaml.safe_load((proto / "_style.yaml").read_text())
FLOW_KEYS = ("link", "residual", "orientation", "pathlength", "label", "ha", "va", "inside", "color", "on_bands", "name")
for layout_file in sorted(proto.glob("*.yaml")):
    if layout_file.name.startswith("_"):
        continue
    stem = layout_file.stem
    if not (target / stem).is_dir():
        continue
    layout = yaml.safe_load(layout_file.read_text())
    canvas = {**style.get("canvas", {}), **layout.get("canvas", {})}
    diagrams = []
    for d in layout["diagrams"]:
        entry = {"component": d["component"]}
        for key in ("prior", "connect", "at", "trunklength", "title_offset", "title"):
            if key in d:
                entry[key] = d[key]
        if "cut" in d:
            entry["cut"] = True
        entry["flows"] = [{k: f[k] for k in FLOW_KEYS if k in f} for f in d["flows"]]
        diagrams.append(entry)
    connectors = [{"link": c["link"], "turns": c.get("turns", []), "label": c.get("label", {})} for c in layout.get("connectors", [])]
    document = {
        "schema": "hisim.sankey_pins/1",
        "source": f"converted from the prototype's hand layout layouts/{stem}.yaml (2026-11-08)",
        "canvas": {"kwh_per_unit": canvas["kwh_per_unit"], "xlim": canvas["xlim"], "ylim": canvas["ylim"]},
        "diagrams": diagrams,
        "connectors": connectors,
    }
    (target / stem / "pins.yaml").write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=170))
    print(stem)

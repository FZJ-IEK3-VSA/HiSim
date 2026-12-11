"""Render every recorded run automatically; write figures/<stem>.png and sweep.json (faults, overlaps, times)."""
import json, shutil, sys, time, traceback
from pathlib import Path
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs
from hisim.postprocessing.energy_balance.figure.engine import LayoutEngine
from hisim.postprocessing.energy_balance.figure.layout import LayoutConstants
from hisim.postprocessing.energy_balance.figure.render import SankeyFigure

root = Path("WORK_DIR/sankey-auto-try")
sets = {"week": (root / "runs", root / "figures"), "year": (Path("WORK_DIR/sankey-matplotlib-proto/runs"), root / "figures_year")}
only = sys.argv[1:] 
results = {}
for name, (runs, figures) in sets.items():
    figures.mkdir(parents=True, exist_ok=True)
    for run in sorted(p for p in runs.iterdir() if p.is_dir() and not p.name.startswith("trial")):
        if only and run.name not in only:
            continue
        entry = {}
        tmp = root / "tmp" / name / run.name
        try:
            t0 = time.time()
            inputs = SankeyInputs.from_result_directory(run)
            layout = LayoutEngine.run(inputs)
            t1 = time.time()
            SankeyFigure.write(layout, tmp, LayoutConstants())
            t2 = time.time()
            shutil.copy(tmp / "overall.png", figures / f"{run.name}.png")
            shutil.copy(tmp / "overall.layout.json", figures / f"{run.name}.layout.json")
            entry = {"layout_s": round(t1 - t0, 2), "render_s": round(t2 - t1, 2), "rounds": layout.rounds, "faults": [f.message for f in layout.faults],
                     "overlaps": [f"{o.kind} {o.first} <> {o.second}" for o in layout.overlaps], "nodes": len(layout.graph.nodes),
                     "routes": {layout.graph.links[k].label: r.shape for k, r in layout.routes.items()}, "kwh_per_unit": layout.kwh_per_unit}
        except Exception as error:  # the sweep records a crash and goes on
            entry = {"crash": f"{type(error).__name__}: {error}", "trace": traceback.format_exc()[-1500:]}
        results[f"{name}/{run.name}"] = entry
        print(f"{name}/{run.name}: " + (entry.get("crash") or f"faults {len(entry['faults'])} overlaps {len(entry['overlaps'])} layout {entry['layout_s']}s render {entry['render_s']}s rounds {entry['rounds']}"), flush=True)
shutil.rmtree(root / "tmp", ignore_errors=True)
out = root / ("sweep.json" if not only else "sweep_partial.json")
out.write_text(json.dumps(results, indent=1, sort_keys=True))

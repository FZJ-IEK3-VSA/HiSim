"""Render every recorded run with the matplotlib.sankey engine; write figures/<stem>.png and sweep.json."""
import json, shutil, sys, time, traceback
from pathlib import Path
from hisim.postprocessing.energy_balance.figure import draw_overall
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs

root = Path("WORK_DIR/sankey-auto-try")
v2 = root / "v3"
wt = Path("WORKTREE")
sets = {
    "week": (root / "runs", v2 / "figures", False),
    "year": (Path("WORK_DIR/sankey-matplotlib-proto/runs"), v2 / "figures_year", False),
    "pins": (wt / "tests" / "sankey_inputs", v2 / "figures_pins", True),
}
only = sys.argv[1:]
results = {}
for name, (runs, figures, use_pins) in sets.items():
    figures.mkdir(parents=True, exist_ok=True)
    for run in sorted(p for p in runs.iterdir() if p.is_dir() and not p.name.startswith("trial")):
        if only and run.name not in only:
            continue
        pins = run / "pins.yaml" if use_pins else None
        if use_pins and not pins.is_file():
            continue
        tmp = v2 / "tmp" / name / run.name
        try:
            t0 = time.time()
            layout, written = draw_overall(SankeyInputs.from_result_directory(run), tmp, pins)
            seconds = time.time() - t0
            if written:
                shutil.copy(tmp / "overall.png", figures / f"{run.name}.png")
                shutil.copy(tmp / "overall.layout.json", figures / f"{run.name}.layout.json")
            routes = {layout.graph.links[k].label: r.shape for k, r in layout.drawing.routes.items()} if layout.drawing else {}
            entry = {"seconds": round(seconds, 2), "rounds": layout.rounds, "faults": [f.message for f in layout.faults], "nothing": layout.nothing_to_draw,
                     "overlaps": [f"{o.kind} {o.first} <> {o.second}" for o in layout.overlaps], "routes": routes, "kwh_per_unit": layout.parameters.kwh_per_unit}
        except Exception as error:  # the sweep records a crash and goes on
            entry = {"crash": f"{type(error).__name__}: {error}", "trace": traceback.format_exc()[-2000:]}
        results[f"{name}/{run.name}"] = entry
        print(f"{name}/{run.name}: " + (entry.get("crash") or f"faults {len(entry['faults'])} overlaps {len(entry['overlaps'])} {entry['seconds']}s rounds {entry['rounds']}"), flush=True)
shutil.rmtree(v2 / "tmp", ignore_errors=True)
(v2 / ("sweep.json" if not only else "sweep_partial.json")).write_text(json.dumps(results, indent=1, sort_keys=True))

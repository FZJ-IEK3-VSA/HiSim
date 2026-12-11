"""Tables of the upward-only evaluation: convergence, totals against 60 s and fix60, the n distribution, the timing.

Usage: tables.py  (prints Markdown). Reads ../results/<label> (the earlier runs) and upward/results/<label>.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "WORK_DIR/stratified-substep/scripts")
import analyze  # noqa: E402  pylint: disable=wrong-import-position

OLD = Path("WORK_DIR/stratified-substep/results")
NEW = Path("WORK_DIR/stratified-substep/upward/results")
OLD_TIMING = Path("WORK_DIR/stratified-substep/timing")
KEYS = ["collector_heat_kwh", "backup_heat_kwh", "backup_final_kwh", "tap_heat_kwh", "unmet_kwh", "standby_loss_kwh"]
NAMES = ["collector", "backup heat", "backup final", "tap", "unmet", "standby"]


def totals(label, root):
    """Return analyze.totals for a run under root."""
    analyze.RES = root
    return analyze.totals(label)


def exists(label, root):
    """Whether a finished run lies under root."""
    return (root / label / "run_stats.json").exists()


def pct(v, ref):
    """Return the deviation in %."""
    return 100.0 * (v / ref - 1.0)


def totals_table(twin):
    """Print the totals of one twin against the 60 s reference, and against fix60 at the same step length."""
    ref = totals(f"{twin}_strat_60", OLD)
    print(f"\n#### {twin} twin (kWh; first % against stratified 60 s, second against fix60 at the same step)\n")
    print("| variant | " + " | ".join(NAMES) + " | residual max Wh/step |")
    print("|---|" + "---|" * (len(NAMES) + 1))
    rows = [(f"{twin}_strat_60", OLD, "stratified 60 s (ref)", None)]
    for dt in (900, 3600):
        rows.append((f"{twin}_strat_fix60_{dt}", OLD, f"fix60 {dt} s", None))
        rows.append((f"{twin}_upward_{dt}", NEW, f"upward-only {dt} s", f"{twin}_strat_fix60_{dt}"))
        rows.append((f"{twin}_fix300_{dt}", NEW, f"fixed 300 s sub-steps {dt} s (extra)", f"{twin}_strat_fix60_{dt}"))
    rows.append((f"{twin}_upward_60", NEW, "upward-only 60 s", None))
    for label, root, name, against in rows:
        if not exists(label, root):
            print(f"| {name} | " + " | ".join(["(not run)"] * len(NAMES)) + " | |")
            continue
        r = totals(label, root)
        a = totals(against, OLD) if against else None
        cells = []
        for k in KEYS:
            v = r[k]
            if label == ref["label"] or k == "unmet_kwh":
                cells.append(f"{v:.1f}")
            else:
                c = f"{v:.1f} ({pct(v, ref[k]):+.1f}%"
                c += f"; {pct(v, a[k]):+.1f}%)" if a else ")"
                cells.append(c)
        cells.append(f"{r.get('internal_residual_max_abs_wh', r['residual_max_abs_wh']):.1e}")
        print(f"| {name} | " + " | ".join(cells) + " |")


def convergence_table():
    """Print passes per step for every run of the comparison."""
    print("\n| run | steps | passes mean | passes max | steps with forced passes (>= 13 passes) | finished |")
    print("|---|---|---|---|---|---|")
    for twin in ("hp", "gas"):
        for label, root in [(f"{twin}_strat_60", OLD), (f"{twin}_upward_60", NEW)] + [
            (f"{twin}_{v}_{dt}", root) for dt in (900, 3600) for v, root in (("strat_fix60", OLD), ("upward", NEW), ("fix300", NEW))
        ]:
            if not exists(label, root):
                print(f"| {label} | | | | | no |")
                continue
            s = json.loads((root / label / "run_stats.json").read_text())
            forced = int((np.load(root / label / "passes.npy") >= 13).sum())
            print(f"| {label} | {s['steps']} | {s['mean_passes']:.2f} | {s['max_passes']} | {forced} | yes |")


def n_table():
    """Print the distribution of the converged pass's n, and how often an earlier pass held n above ceil(Co)."""
    print("\n| run | mean n | n=1 | n=2 | n=3 | n=4 | n=5 | n=6 | n=7 | n≥8 | max n | steps with n > ceil(Co_max) of the last pass |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for twin in ("hp", "gas"):
        for dt in (60, 900, 3600):
            label = f"{twin}_upward_{dt}"
            if not exists(label, NEW):
                continue
            frame = pd.read_pickle(NEW / label / "columns.pkl")
            n = analyze.col(frame, "DHWStorage", "NumberOfSubsteps").to_numpy().astype(int)
            co = analyze.col(frame, "DHWStorage", "LargestCourantNumberOfStep").to_numpy()
            ceil_co = np.maximum(1, np.ceil(co - 1e-12)).astype(int)
            raised = int((n > ceil_co).sum())
            share = [100.0 * np.mean(n == k) for k in range(1, 8)] + [100.0 * np.mean(n >= 8)]
            print(f"| {label} | {n.mean():.2f} | " + " | ".join(f"{x:.1f}%" for x in share)
                  + f" | {n.max()} | {raised} ({100.0 * raised / len(n):.2f}%) |")


def timing_table():
    """Print the cylinder's own time and its share of the loop, from the timing.json files."""
    print("\n| twin | dt | variant | source | loop s | cylinder s | cylinder share | layer step s | sub-steps per call |")
    print("|---|---|---|---|---|---|---|---|---|")
    for twin in ("hp", "gas"):
        for dt in (900, 3600):
            entries = []
            if twin == "hp":
                entries += [("mixed", OLD_TIMING / f"run_hp_mixed_{dt}", "timing/ (earlier)"),
                            ("fix60", OLD_TIMING / f"run_hp_strat_{dt}", "timing/ (earlier)")]
            entries += [("mixed", NEW / f"{twin}_mixed_{dt}", "this session"),
                        ("fix60", NEW / f"{twin}_fix60_{dt}", "this session"),
                        ("upward-only", NEW / f"{twin}_upward_{dt}", "this session"),
                        ("fix300 (extra)", NEW / f"{twin}_fix300_{dt}", "this session")]
            for variant, path, source in entries:
                f = path / "timing.json"
                if not f.exists():
                    continue
                t = json.loads(f.read_text())
                per_call = t["substeps"] / t["layer_step_calls"] if t.get("substeps") and t["layer_step_calls"] else float("nan")
                per_call_s = "-" if math.isnan(per_call) else f"{per_call:.2f}"
                print(f"| {twin} | {dt} | {variant} | {source} | {t['loop_s']:.1f} | {t['cylinder_i_simulate_s']:.1f} | "
                      f"{100 * t['cylinder_i_simulate_s'] / t['loop_s']:.1f}% | {t['layer_step_s']:.1f} | {per_call_s} |")


def fix60_rerun_check():
    """Print whether the fix60 reruns of this session reproduce the earlier fix60 totals."""
    print("\n| rerun | max abs deviation of the six totals from the earlier fix60 run, kWh |")
    print("|---|---|")
    for twin in ("hp", "gas"):
        for dt in (900, 3600):
            label = f"{twin}_fix60_{dt}"
            if not exists(label, NEW):
                continue
            a, b = totals(label, NEW), totals(f"{twin}_strat_fix60_{dt}", OLD)
            print(f"| {label} | {max(abs(a[k] - b[k]) for k in KEYS):.2e} |")


if __name__ == "__main__":
    print("### Convergence")
    convergence_table()
    print("\n### Totals")
    totals_table("hp")
    totals_table("gas")
    print("\n### n distribution (the converged pass's n per step)")
    n_table()
    print("\n### Timing")
    timing_table()
    print("\n### fix60 reruns")
    fix60_rerun_check()

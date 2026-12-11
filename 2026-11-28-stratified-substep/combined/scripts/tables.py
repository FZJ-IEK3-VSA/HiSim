"""Tables of the COMBINED evaluation (N = 20): convergence, twin totals, #94 cases, n distribution, cost.

Usage: tables.py  (prints Markdown). Reads combined/results/<label>/ and, for the N = 5 #94 numbers,
stratified-solar-94/results/<case>_strat/.
"""
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, "WORK_DIR/stratified-solar-94/scripts")
import analyze  # noqa: E402  pylint: disable=wrong-import-position

ROOT = Path("WORK_DIR/stratified-substep/combined/results")
OLD94 = Path("WORK_DIR/stratified-solar-94/results")
LAYERS = Path("WORK_DIR/stratified-substep/upward/layers")
KEYS = ["collector_heat_kwh", "backup_heat_kwh", "backup_final_kwh", "tap_heat_kwh", "unmet_kwh", "standby_loss_kwh"]
NAMES = ["collector", "backup heat", "backup final", "tap", "unmet", "standby"]
CASES = {"hp4": 4, "hp10": 10, "gas0": 0, "gas4": 4, "gas6": 6, "gas10": 10}


def exists(label, root=ROOT):
    """Whether a finished run lies under root."""
    return (root / label / "run_stats.json").exists()


def totals(label, root=ROOT):
    """Return analyze.totals of a run under root."""
    analyze.RES = root
    return analyze.totals(label)


def pct(v, ref):
    """Return the deviation in %."""
    return 100.0 * (v / ref - 1.0) if ref else float("nan")


def n_stats(label):
    """Return the converged pass's n statistics of a stratified run, plus the pass counters of timing.json."""
    frame = pd.read_pickle(ROOT / label / "columns.pkl")
    dt = (frame.index[1] - frame.index[0]).total_seconds()
    n = analyze.col(frame, "DHWStorage", "NumberOfSubsteps").to_numpy().astype(int)
    co = analyze.col(frame, "DHWStorage", "LargestCourantNumberOfStep").to_numpy()
    floor = int(math.ceil(dt / 60.0 - 1e-12))
    ceil_co = np.maximum(1, np.ceil(co - 1e-12)).astype(int)
    free = co == 0.0
    t = json.loads((ROOT / label / "timing.json").read_text())
    return {
        "steps": len(n), "mean_n": n.mean(), "n1": np.mean(n == 1), "max_n": int(n.max()), "floor": floor,
        "at_floor": np.mean((n == floor) & ~free),
        "courant_above_floor": int(((ceil_co > floor) & ~free).sum()),
        "max_above": int(((n > np.maximum(floor, ceil_co)) & ~free).sum()),
        "free": int(free.sum()), "free_n1": int((free & (n == 1)).sum()),
        "max_co": float(co.max()), "timing": t,
    }


def convergence_table(labels):
    """Print passes per step for each run."""
    print("\n| run | steps | passes mean | passes max | forced steps (>= 13 passes) | finished |")
    print("|---|---|---|---|---|---|")
    for label in labels:
        if not exists(label):
            print(f"| {label} | | | | | **no** |")
            continue
        s = json.loads((ROOT / label / "run_stats.json").read_text())
        forced = int((np.load(ROOT / label / "passes.npy") >= 13).sum())
        print(f"| {label} | {s['steps']} | {s['mean_passes']:.2f} | {s['max_passes']} | {forced} | yes |")


def twin_table(twin):
    """Print one twin's totals against its 60 s COMBINED reference."""
    ref_label = f"{twin}_comb_60"
    print(f"\n#### {twin} twin (kWh, % against the 60 s reference)\n")
    print("| variant | " + " | ".join(NAMES) + " | collector inlet °C | residual max Wh/step |")
    print("|---|" + "---|" * (len(NAMES) + 2))
    ref = totals(ref_label) if exists(ref_label) else None
    rows = [(ref_label, "60 s reference (COMBINED, N 20)")]
    for dt in (900, 3600):
        rows += [(f"{twin}_comb_{dt}", f"COMBINED {dt} s"), (f"{twin}_fix_{dt}", f"FIXED_LENGTH 60 s, {dt} s")]
    for label, name in rows:
        if not exists(label):
            print(f"| {name} | (not run) |")
            continue
        r = totals(label)
        cells = []
        for k in KEYS:
            if ref is None or label == ref_label or k == "unmet_kwh":
                cells.append(f"{r[k]:.1f}")
            else:
                cells.append(f"{r[k]:.1f} ({pct(r[k], ref[k]):+.2f}%)")
        cells.append(f"{r.get('collector_inlet_heat_weighted_degc', float('nan')):.2f}")
        cells.append(f"{max(r['balance_residual_max_abs_wh'], r.get('internal_residual_max_abs_wh', 0.0)):.1e}")
        print(f"| {name} | " + " | ".join(cells) + " |")


def case_table():
    """Print the #94 cases: COMBINED against FIXED_LENGTH (both N = 20, 900 s), and the N = 5 run."""
    print("\n| case | variant | collector kWh/a | kWh/(m²·a) | solar share | backup heat kWh/a | backup final kWh/a | standby kWh/a | unmet kWh/a | collector inlet °C | residual max Wh/step |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for case, area in CASES.items():
        rows = [(f"{case}_fix_900", ROOT, "FIXED_LENGTH N 20"), (f"{case}_comb_900", ROOT, "COMBINED N 20"),
                (f"{case}_strat", OLD94, "FIXED_LENGTH N 5 (#94 run)"), (f"{case}_mixed_900", ROOT, "mixed")]
        fix = totals(f"{case}_fix_900") if exists(f"{case}_fix_900") else None
        for label, root, name in rows:
            if not exists(label, root):
                print(f"| {case} | {name} | (not run) |")
                continue
            r = totals(label, root)
            def c(k, digits=1, r=r, label=label):
                v = r[k]
                s = f"{v:.{digits}f}"
                if fix is not None and label != f"{case}_fix_900" and fix[k]:
                    s += f" ({pct(v, fix[k]):+.2f}%)"
                return s
            yield_ = f"{r['collector_heat_kwh'] / area:.1f}" if area else "–"
            share = f"{100 * r['solar_share']:.2f}%" if area else "–"
            if fix is not None and area and label != f"{case}_fix_900":
                share += f" ({100 * (r['solar_share'] - fix['solar_share']):+.2f} pt)"
            print(f"| {case} | {name} | {c('collector_heat_kwh')} | {yield_} | {share} | {c('backup_heat_kwh')} | {c('backup_final_kwh')} | "
                  f"{c('standby_loss_kwh')} | {r['unmet_kwh']:.1f} | {r.get('collector_inlet_heat_weighted_degc', float('nan')):.1f} | "
                  f"{max(r['balance_residual_max_abs_wh'], r.get('internal_residual_max_abs_wh', 0.0)):.1e} |")


def n_table(labels):
    """Print the n distribution of the converged pass, and the pass-level counters."""
    print("\n| run | floor | max Co | mean n | n = 1 | n = floor (flowing) | max n | steps ceil(Co) > floor | steps raised by the running max | "
          "flow-free steps (all n = 1?) | passes: flow-free / Co guard / running max raised | steps with flowing and flow-free passes | sub-steps per pass |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for label in labels:
        if not exists(label):
            continue
        s = n_stats(label)
        t = s["timing"]
        steps = s["steps"]
        calls = t["layer_step_calls"]
        print(f"| {label} | {s['floor']} | {s['max_co']:.1f} | {s['mean_n']:.2f} | {100 * s['n1']:.1f}% | {100 * s['at_floor']:.1f}% | {s['max_n']} | "
              f"{s['courant_above_floor']} ({100 * s['courant_above_floor'] / steps:.2f}%) | {s['max_above']} ({100 * s['max_above'] / steps:.2f}%) | "
              f"{s['free']} ({100 * s['free'] / steps:.1f}%; {'yes' if s['free'] == s['free_n1'] else s['free_n1']}) | "
              f"{100 * t['passes_flow_free'] / calls:.1f}% / {100 * t['passes_courant_above_floor'] / calls:.2f}% / {100 * t['passes_running_max_above'] / calls:.2f}% | "
              f"{t['steps_mixed_flow']} | {t['substeps'] / calls:.2f} |")


def cost_table(groups):
    """Print loop and cylinder time per run."""
    print("\n| case | dt | variant | loop s | cylinder s | cylinder share | sub-steps per pass | extra loop s over mixed | COMBINED saves of FIXED's extra |")
    print("|---|---|---|---|---|---|---|---|---|")
    for case, dt, labels in groups:
        tim = {}
        for variant, label in labels:
            f = ROOT / label / "timing.json"
            if f.exists():
                tim[variant] = json.loads(f.read_text())
        mixed = tim.get("mixed")
        for variant, t in tim.items():
            per = f"{t['substeps'] / t['layer_step_calls']:.2f}" if t["layer_step_calls"] else "–"
            extra = f"{t['loop_s'] - mixed['loop_s']:+.1f}" if mixed and variant != "mixed" else ""
            save = ""
            if variant == "COMBINED" and mixed and "FIXED_LENGTH" in tim:
                fx = tim["FIXED_LENGTH"]["loop_s"] - mixed["loop_s"]
                save = f"{100 * (tim['FIXED_LENGTH']['loop_s'] - t['loop_s']) / fx:.0f}%" if fx > 0 else "–"
            print(f"| {case} | {dt} | {variant} | {t['loop_s']:.1f} | {t['cylinder_i_simulate_s']:.1f} | "
                  f"{100 * t['cylinder_i_simulate_s'] / t['loop_s']:.1f}% | {per} | {extra} | {save} |")


def reuse_check():
    """Print whether this session's FIXED_LENGTH hp4 run equals the layer study's hp4_n20 (old prototype code, same worktree)."""
    if exists("hp4_fix_900") and exists("hp4_n20", LAYERS):
        a, b = totals("hp4_fix_900"), totals("hp4_n20", LAYERS)
        print(f"\nhp4 FIXED_LENGTH N 20 against upward/layers/hp4_n20: max abs deviation of the six totals {max(abs(a[k] - b[k]) for k in KEYS):.2e} kWh")


if __name__ == "__main__":
    twins = [f"{t}_{v}_{dt}" for t in ("hp", "gas") for v, dts in (("comb", (60, 900, 3600)), ("fix", (900, 3600))) for dt in dts]
    twins = sorted(twins, key=lambda x: (x.split("_")[0], int(x.split("_")[-1]), x))
    cases = [f"{c}_{v}_900" for c in CASES for v in ("comb", "fix")]
    print("### Convergence")
    convergence_table(twins + [f"{t}_mixed_{dt}" for t in ("hp", "gas") for dt in (900, 3600)] + cases + [f"{c}_mixed_900" for c in CASES])
    print("\n### Twins")
    twin_table("hp")
    twin_table("gas")
    print("\n### #94 cases (900 s; % against FIXED_LENGTH N 20)")
    case_table()
    print("\n### n distribution")
    n_table(twins + cases)
    print("\n### Cost")
    groups = [(t, dt, [("mixed", f"{t}_mixed_{dt}"), ("FIXED_LENGTH", f"{t}_fix_{dt}"), ("COMBINED", f"{t}_comb_{dt}")]) for t in ("hp", "gas") for dt in (900, 3600)]
    groups += [(c, 900, [("mixed", f"{c}_mixed_900"), ("FIXED_LENGTH", f"{c}_fix_900"), ("COMBINED", f"{c}_comb_900")]) for c in CASES]
    groups += [(t, 60, [("COMBINED", f"{t}_comb_60")]) for t in ("hp", "gas")]
    cost_table(groups)
    reuse_check()

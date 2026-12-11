import sys, json, subprocess
sys.path.insert(0, "WORK_DIR/stratified-substep/scripts")
from analyze import totals
keys = ['collector_heat_kwh','backup_heat_kwh','backup_final_kwh','tap_heat_kwh','unmet_kwh','standby_loss_kwh','stored_change_kwh']
for twin in ("hp", "gas"):
    ref = totals(f"{twin}_strat_60")
    labels = [f"{twin}_strat_60", f"{twin}_strat_fix60_900", f"{twin}_strat_fix60_3600", f"{twin}_mixed_60", f"{twin}_mixed_900", f"{twin}_mixed_3600"]
    print(f"\n### {twin}")
    print("| variant | " + " | ".join(keys) + " | residual max abs Wh/step | mean / max passes | loop wall s | max n |")
    print("|" + "---|" * (len(keys) + 5))
    for l in labels:
        r = totals(l)
        cells = []
        for k in keys:
            v = r[k]
            if l == ref["label"] or k in ("unmet_kwh", "stored_change_kwh"):
                cells.append(f"{v:.1f}")
            else:
                cells.append(f"{v:.1f} ({100*(v/ref[k]-1):+.1f} %)")
        cells.append(f"{r.get('internal_residual_max_abs_wh', r['residual_max_abs_wh']):.1e}")
        cells.append(f"{r['mean_passes']:.2f} / {r['max_passes']}")
        cells.append(f"{r['loop_wall_time_s']:.0f}")
        cells.append(str(r.get('max_substeps', '-')))
        print(f"| {l} | " + " | ".join(cells) + " |")

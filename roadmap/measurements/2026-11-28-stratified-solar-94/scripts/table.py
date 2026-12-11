"""Markdown tables of the 12 runs (plus sensitivity) from analyze.totals."""
import sys

sys.path.insert(0, "WORK_DIR/stratified-solar-94/scripts")
from analyze import totals  # noqa: E402

AREA = {"hp4": 4, "hp10": 10, "gas0": 0, "gas4": 4, "gas6": 6, "gas10": 10}
TRIAGE = {"hp4": (682.9, 2396.5, 0.22), "hp10": (1172.9, 1923.8, 0.38), "gas4": (586.5, 2535.7, 0.19),
          "gas6": (766.5, 2360.6, 0.25), "gas10": (988.7, 2147.5, 0.32), "gas0": (None, 3108.8, None)}
print("| case | area m² | backup | variant | collector heat kWh/a | kWh/(m²·a) | backup heat kWh/a | backup final kWh/a | tap kWh/a | unmet kWh/a | standby loss kWh/a | solar share | pump el. kWh/a | collector inlet °C (heat-weighted) | ΔU kWh | max abs balance residual Wh/step |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for case in ("hp4", "hp10", "gas4", "gas6", "gas10", "gas0"):
    tri = TRIAGE[case]
    a = AREA[case]
    backup = "heat pump" if case.startswith("hp") else "gas"
    if tri[0] is not None:
        print(f"| {case} | {a} | {backup} | triage c3d1935e2 (mixed) | {tri[0]:.0f} | {tri[0]/a:.0f} | {tri[1]:.0f} | – | – | – | – | {tri[2]*100:.0f} % | – | – | – | – |")
    else:
        print(f"| {case} | – | {backup} | triage c3d1935e2 (mixed) | – | – | {tri[1]:.0f} | – | – | – | – | – | – | – | – | – |")
    for variant in ("mixed", "strat"):
        t = totals(f"{case}_{variant}")
        c = t["collector_heat_kwh"]
        per = f"{c/a:.0f}" if a else "–"
        pump = f"{t['collector_pump_electricity_kwh']:.1f}" if a else "–"
        inlet = f"{t['collector_inlet_heat_weighted_degc']:.1f}" if a else "–"
        name = "mixed (f7405fae0)" if variant == "mixed" else "**stratified**"
        print(f"| {case} | {a or '–'} | {backup} | {name} | {c:.0f} | {per} | {t['backup_heat_kwh']:.0f} | {t['backup_final_kwh']:.0f} | {t['tap_heat_kwh']:.0f} | "
              f"{t['unmet_kwh']:.1f} | {t['standby_loss_kwh']:.0f} | {t['solar_share']*100:.0f} % | {pump} | {inlet} | {t['stored_change_kwh']:.1f} | {t['balance_residual_max_abs_wh']:.1e} |")

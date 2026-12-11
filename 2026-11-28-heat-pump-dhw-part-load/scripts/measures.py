"""Hot-water measures of the heat pump per run. Usage: measures.py <results dir> <ref label> <label> [<label> ...]

Prints a markdown table: hot-water heat, hot-water electricity (compressor), the rod's electricity in hot-water steps,
COP for hot water (heat over compressor plus rod electricity in hot-water steps), unmet hot water, space-heating
electricity, the mean actual hot-water ratio in hot-water steps, and the deviation of each energy from the reference.
"""
import json
import sys
from pathlib import Path

import pandas as pd


def col(frame, component, field, default=None):
    """Return the column of a component's field, or ``default`` when it is missing."""
    matches = [c for c in frame.columns if c.startswith(f"{component} - {field} [")]
    if not matches:
        if default is not None:
            return default
        raise KeyError(f"{component} {field}")
    assert len(matches) == 1, matches
    return frame[matches[0]]


def measures(results, label):
    """Return the hot-water measures of one run, energies in kWh."""
    frame = pd.read_pickle(Path(results) / label / "columns.pkl")
    stats = json.loads((Path(results) / label / "run_stats.json").read_text())
    dt = (frame.index[1] - frame.index[0]).total_seconds()
    kwh = dt / 3600.0 / 1000.0
    hp = "MoreAdvancedHeatPumpHPLib"
    dhw_mode = col(frame, hp, "OnOffStateHeatpump") == 2
    heat = col(frame, hp, "ThermalOutputPowerDHW").sum() * kwh
    el = col(frame, hp, "ElectricalInputPowerDHW").sum() * kwh
    rod = col(frame, hp, "ElectricalInputPowerHeatingRod").where(dhw_mode, 0.0).sum() * kwh
    ratio = col(frame, hp, "ActualPartLoadRatioDhw", default=dhw_mode.astype(float))
    return {
        "label": label,
        "hw_heat": heat,
        "hw_el": el,
        "hw_rod": rod,
        "hw_cop": heat / (el + rod) if el + rod > 0 else float("nan"),
        "unmet": col(frame, "DHWStorage", "ThermalEnergyUnmetDHWInWattHour").sum() / 1000.0,
        "sh_el": col(frame, hp, "ElectricalInputPowerSH").sum() * kwh,
        "hw_hours": float((ratio.where(dhw_mode, 0.0)).sum() * dt / 3600.0),
        "mean_ratio": float(ratio[dhw_mode].mean()) if dhw_mode.any() else float("nan"),
        "mean_passes": stats["mean_passes"],
        "max_passes": stats["max_passes"],
        "loop_s": stats["loop_wall_time_s"],
    }


def main():
    """Print the table."""
    results, ref_label, labels = sys.argv[1], sys.argv[2], sys.argv[3:]
    ref = measures(results, ref_label)
    print("| run | hot-water heat, kWh | hot-water el., kWh | rod in DHW, kWh | COP DHW | unmet, kWh | SH el., kWh | DHW hours | mean DHW ratio | passes mean/max | loop s |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for label in labels:
        m = measures(results, label)

        def cell(key):
            if label == ref_label:
                return f"{m[key]:.1f}"
            return f"{m[key]:.1f} ({100 * (m[key] / ref[key] - 1):+.2f} %)"

        print(
            f"| {label} | {cell('hw_heat')} | {cell('hw_el')} | {m['hw_rod']:.2f} | {m['hw_cop']:.3f} | {m['unmet']:.1f} | "
            f"{cell('sh_el')} | {m['hw_hours']:.0f} | {m['mean_ratio']:.3f} | {m['mean_passes']:.2f}/{m['max_passes']} | {m['loop_s']:.0f} |"
        )


if __name__ == "__main__":
    main()

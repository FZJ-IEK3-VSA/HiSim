"""ER89 measurement: per run the 2026-11-03 figures (emitter-runs/scripts/analyse.py) plus the energy manager's figures.

Extra columns per run:
- raise_flip_steps: steps in which the energy manager's raise decision differs between the unforced passes of the step
  (the within-step switching itself); raise_flip_forced: those of them that ended forced.
- raise_h: hours with the raise on (converged value); raise_toggles: converged step-to-step changes of the raise.
- pv_kWh, export_kWh, import_kWh: PV production, electricity to and from the grid.
- hp_el_kWh: heat pump electricity (space heating + hot water); hp_el_raise_kWh: of it, in steps with the raise on.
- hp_from_pv_kWh: heat pump electricity covered by PV in the step, min(hp, max(0, pv - other consumption)) where other
  consumption = total consumption - heat pump; an upper estimate of the surplus that goes into the heat pump.
"""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("WORK_DIR/er89-measure")
spec = importlib.util.spec_from_file_location("analyse", "WORK_DIR/emitter-runs/scripts/analyse.py")
an = importlib.util.module_from_spec(spec)
spec.loader.exec_module(an)
an.BASE = ROOT / "runs"


def extra(name: str) -> dict:
    """Return the energy manager's figures of one run."""
    f = pd.read_csv(ROOT / "runs" / name / "q1_steps.csv.gz", keep_default_na=False, dtype={"ems_decisions": str})
    dt = int(name.split("_")[4])
    kwh = dt / 3600 / 1000
    forced = f["forced"].astype(str).str.lower() == "true"
    ems = f["ems_decisions"].astype(str)
    unforced = ems.str.replace("h", "", regex=False)
    flip = unforced.map(lambda s: len(set(s)) > 1)
    raised = f["L2EMSElectricityController.BuildingTemperatureModifierInKelvin"] > 0
    grid = f["L2EMSElectricityController.TotalElectricityToOrFromGrid"]
    cons = f["L2EMSElectricityController.TotalElectricityConsumption"]
    pv_cols = [c for c in f.columns if c == "PVSystem.ElectricityOutput"]
    pv = f[pv_cols[0]].abs() if pv_cols else pd.Series(np.nan, index=f.index)
    hp = f["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotalHeatpump"]
    other = (cons - hp).clip(lower=0)
    hp_from_pv = np.minimum(hp, (pv - other).clip(lower=0))
    return {"run": name, "raise_flip_steps": int(flip.sum()), "raise_flip_forced": int((flip & forced).sum()),
            "raise_h": float(raised.sum() * dt / 3600), "raise_toggles": int((raised.astype(int).diff().abs() > 0).sum()),
            "pv_col": pv_cols[0] if pv_cols else "", "pv_kWh": float(pv.sum() * kwh), "export_kWh": float(grid.clip(lower=0).sum() * kwh),
            "import_kWh": float(-grid.clip(upper=0).sum() * kwh), "hp_el_kWh": float(hp.sum() * kwh),
            "hp_el_raise_kWh": float(hp[raised].sum() * kwh), "hp_from_pv_kWh": float(hp_from_pv.sum() * kwh)}


def main() -> None:
    """Write table_er89.csv."""
    names = sorted(p.name for p in (ROOT / "runs").iterdir() if (p / "q1_steps.csv.gz").exists() and (p / "loop_time.txt").exists())
    rows = []
    for n in names:
        r = an.analyse(n)
        r.update(extra(n))
        rows.append(r)
    df = pd.DataFrame(rows).set_index("run")
    df.round(4).to_csv(ROOT / "table_er89.csv")
    if len(sys.argv) > 1:
        cols = ["frc", "frcV", "raise_flip_steps", "raise_flip_forced", "min", "hBel", "pmean", "wall_s", "raise_h",
                "export_kWh", "import_kWh", "hp_el_kWh", "hp_from_pv_kWh", "pv_col"]
        print(df[cols].round(2).to_string())


if __name__ == "__main__":
    main()

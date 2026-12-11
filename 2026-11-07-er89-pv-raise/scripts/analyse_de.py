"""ER89 d/e measurement: per run the 2026-11-03 figures (emitter-runs/scripts/analyse.py) plus the energy manager's and
the PV figures. Writes table_er89_de.csv from runs_de/.

Extra columns per run:
- raise_flip_steps / raise_flip_forced: steps whose unforced passes disagree on the raise (PV mode); of them forced.
- raise_cycle_steps / raise_cycle_forced: steps whose unforced passes after the first disagree (a limit cycle, not
  the first pass's warm-start transient); of them forced.
- frc_noflip: forced steps without any raise switching between passes (what the fix cannot touch).
- raise_h, raise_toggles: hours with the raise on; converged step-to-step changes of it.
- hp_starts: steps whose OnOffStateHeatpump is not 0 after a step where it is 0 (published track; at 900 s a step at
  part-load ratio 0 counts as off).
- pv_kWh, export_kWh, import_kWh, selfcons_kWh = pv - export, selfcons_pct = selfcons / pv.
- hp_el_kWh: heat pump electricity (space heating + hot water); hp_el_raise_kWh: of it in steps with the raise on.
- hp_pv_raise_kWh: in steps with the raise on, min(hp, max(0, pv - residents - battery charging)): the heat pump's
  electricity that PV covers after the household and the battery (battery first, the owner's priority).
- import_raise_kWh: grid import in steps with the raise on.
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
an.BASE = ROOT / "runs_de"


def extra(name: str) -> dict:
    """Return the energy manager's and the PV figures of one run."""
    f = pd.read_csv(ROOT / "runs_de" / name / "q1_steps.csv.gz", keep_default_na=False, dtype={"ems_decisions": str})
    dt = int(name.split("_")[4])
    kwh = dt / 3600 / 1000
    forced = f["forced"].astype(str).str.lower() == "true"
    unforced = f["ems_decisions"].astype(str).str.replace("h", "", regex=False)
    flip = unforced.map(lambda s: len(set(s)) > 1)
    cycle = unforced.map(lambda s: len(set(s[1:])) > 1)
    raised = f["L2EMSElectricityController.BuildingTemperatureModifierInKelvin"].astype(float) > 0
    grid = f["L2EMSElectricityController.TotalElectricityToOrFromGrid"].astype(float)
    pv = f["PVSystem.ElectricityOutput"].astype(float).abs()
    res = f["UTSPConnector.ElectricalPowerConsumption"].astype(float)
    charge = f["Battery.AcBatteryPowerUsed"].astype(float).clip(lower=0)
    hp = f["MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotalHeatpump"].astype(float)
    state = f["MoreAdvancedHeatPumpHPLib.OnOffStateHeatpump"].astype(float)
    starts = int(((state != 0) & (state.shift(1, fill_value=0) == 0)).sum())
    hp_pv = np.minimum(hp, (pv - res - charge).clip(lower=0))
    imp = -grid.clip(upper=0)
    pv_kwh = float(pv.sum() * kwh)
    export = float(grid.clip(lower=0).sum() * kwh)
    return {"run": name, "raise_flip_steps": int(flip.sum()), "raise_flip_forced": int((flip & forced).sum()),
            "frc_noflip": int((forced & ~flip).sum()), "raise_cycle_steps": int(cycle.sum()),
            "raise_cycle_forced": int((cycle & forced).sum()),
            "raise_h": float(raised.sum() * dt / 3600), "raise_toggles": int((raised.astype(int).diff().abs() > 0).sum()),
            "hp_starts": starts, "pv_kWh": pv_kwh, "export_kWh": export, "import_kWh": float(imp.sum() * kwh),
            "selfcons_kWh": pv_kwh - export, "selfcons_pct": 100 * (pv_kwh - export) / pv_kwh if pv_kwh > 0 else np.nan,
            "hp_el_kWh": float(hp.sum() * kwh), "hp_el_raise_kWh": float(hp[raised].sum() * kwh),
            "hp_pv_raise_kWh": float(hp_pv[raised].sum() * kwh), "import_raise_kWh": float(imp[raised].sum() * kwh)}


def main() -> None:
    """Write table_er89_de.csv."""
    names = sorted(p.name for p in (ROOT / "runs_de").iterdir() if (p / "q1_steps.csv.gz").exists() and (p / "loop_time.txt").exists())
    if len(sys.argv) > 1:
        names = [n for n in names if any(a in n for a in sys.argv[1:])]
    rows = []
    for n in names:
        r = an.analyse(n)
        r.update(extra(n))
        rows.append(r)
    df = pd.DataFrame(rows).set_index("run")
    out = ROOT / ("table_er89_de.csv" if len(sys.argv) == 1 else "table_er89_de_partial.csv")
    df.round(4).to_csv(out)
    cols = ["frc", "frcV", "frc_noflip", "raise_flip_steps", "hp_starts", "min", "hBel", "pmean", "wall_s", "raise_h",
            "selfcons_kWh", "import_kWh", "hp_el_kWh", "hp_el_raise_kWh", "hp_pv_raise_kWh", "import_raise_kWh"]
    print(df[cols].round(2).to_string())


if __name__ == "__main__":
    main()

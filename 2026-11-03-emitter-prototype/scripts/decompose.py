"""Q3: decompose the yearly heat a valve variant delivers above ideal delivery into the 5R1C loss terms.

Every watt the heating delivers leaves the 5R1C building through three conductances to the outside (ISO 13790 annex C):
ventilation from the air node (H_ve), windows from the surface node (H_tr_w) and the opaque envelope from the mass node
(H_tr_em). Over a year the stored heat nearly cancels and the gains are the same in every variant, so

    dQ = H_ve d<T_air - T_out> + H_tr_w d<T_s - T_out> + H_tr_em d<T_m - T_out> + residual,

d meaning variant minus ideal delivery, <> the yearly mean. Two parts are separated:
- band: the air node warmer on average, H_air d<T_air>, with H_air the steady-state conductance from the air node to the
  outside when the heat enters the air node (the surface and mass then rise by the fixed shares of the air's rise);
- node split: the rest of the loss change, the surface and mass warmer than that share because heat enters them;
- vent: heat delivered in steps where the occupants' airing (room above 25 degC) resets the air temperature; the building
  books it through no conductance, so it is lost (a modelling artefact, see the report);
- resid: what is left, the change of stored heat over the year.
The counterfactual runs (heat into the air node: pvair, pvcair, pv0air, pvpiair) check the split independently.
"""

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path("WORK_DIR/emitter-runs/runs")
H = json.loads((Path(__file__).parent / "house_conductances.json").read_text())


def air_conductance(h: dict) -> float:
    """Return the steady-state conductance from the air node to the outside, heat entering the air node, W/K."""
    mass_path = 1 / (1 / h["H_tr_ms"] + 1 / h["H_tr_em"])
    surface_path = 1 / (1 / h["H_tr_is"] + 1 / (h["H_tr_w"] + mass_path))
    return h["H_ve"] + surface_path


def means(name: str) -> dict:
    """Return a run's yearly means and energies."""
    f = pd.read_csv(BASE / name / "q1_steps.csv.gz", keep_default_na=False)
    dt = int(name.split("_")[4])
    hours = dt / 3600
    t_out = f["Weather.TemperatureOutside"].astype(float)
    air = f["Building.TemperatureIndoorAir"].astype(float)
    surface = f["Building.TemperatureInternalSurface"].astype(float)
    mass = f["Building.TemperatureMeanThermalMass"].astype(float)
    season = f["HeatingCurveController.HeatingSeason"].astype(float) > 0.5
    q = f["HeatDistributionSystem.ThermalPowerDelivered"].astype(float)
    gains = f["Building.SolarGainThroughWindows"].astype(float) + f["Building.InternalHeatGainsFromOccupancy"].astype(float)
    n = len(f)
    return {
        "n": n, "hours": hours,
        "Q_kWh": q.sum() * hours / 1000,
        "gains_kWh": gains.sum() * hours / 1000,
        "dTair": (air - t_out).mean(), "dTs": (surface - t_out).mean(), "dTm": (mass - t_out).mean(),
        "Tair_hs": air[season].mean(), "Top_hs": (0.3 * air + 0.7 * surface)[season].mean(),
        "Tair_hs_q": air[season & (q > 0)].mean() if (season & (q > 0)).any() else np.nan,
        "window_h": f["Building.OpenWindow"].astype(float).sum() * hours,
        # heat delivered in steps whose air temperature the occupants' airing resets: booked by no conductance
        "Qvent_kWh": (q * f["Building.OpenWindow"].astype(float)).sum() * hours / 1000,
    }


def main() -> None:
    names = sorted(p.name for p in BASE.iterdir() if (p / "q1_steps.csv.gz").exists() and "_year_" in p.name)
    groups = {}
    for n in names:
        house, gen, emitter, period, dt, variant = n.split("_")[:6]
        groups.setdefault((house, gen, emitter), {})[variant] = n
    rows = []
    for (house, gen, emitter), variants in sorted(groups.items()):
        if "base" not in variants:
            continue
        h = H[house]
        h_air = air_conductance(h)
        b = means(variants["base"])
        hours_total = b["n"] * b["hours"]
        for variant, name in sorted(variants.items()):
            if variant in ("base", "today"):
                continue
            m = means(name)
            d_ve = h["H_ve"] * (m["dTair"] - b["dTair"]) * hours_total / 1000
            d_w = h["H_tr_w"] * (m["dTs"] - b["dTs"]) * hours_total / 1000
            d_em = h["H_tr_em"] * (m["dTm"] - b["dTm"]) * hours_total / 1000
            d_loss = d_ve + d_w + d_em
            band = h_air * (m["dTair"] - b["dTair"]) * hours_total / 1000
            dq = m["Q_kWh"] - b["Q_kWh"]
            rows.append({
                "house": house, "gen": gen, "emitter": emitter, "variant": variant,
                "Q_base_kWh": b["Q_kWh"], "dQ_kWh": dq, "dQ%": 100 * dq / b["Q_kWh"],
                "dTair_K": m["dTair"] - b["dTair"], "dTs_K": m["dTs"] - b["dTs"], "dTm_K": m["dTm"] - b["dTm"],
                "dLoss_kWh": d_loss, "residual_kWh": dq - d_loss,
                "band_kWh": band, "node_kWh": d_loss - band,
                "band%": 100 * band / b["Q_kWh"], "node%": 100 * (d_loss - band) / b["Q_kWh"],
                "vent%": 100 * (m["Qvent_kWh"] - b["Qvent_kWh"]) / b["Q_kWh"],
                "resid%": 100 * (dq - d_loss - (m["Qvent_kWh"] - b["Qvent_kWh"])) / b["Q_kWh"],
                "Tair_hs": m["Tair_hs"], "Tair_hs_base": b["Tair_hs"], "Top_hs": m["Top_hs"], "Top_hs_base": b["Top_hs"],
                "H_air_W_K": h_air,
            })
    df = pd.DataFrame(rows)
    pd.set_option("display.width", 300)
    pd.set_option("display.max_columns", 40)
    print(df.round(2).to_string(index=False))
    if len(sys.argv) > 1:
        df.round(4).to_csv(sys.argv[1], index=False)


if __name__ == "__main__":
    main()

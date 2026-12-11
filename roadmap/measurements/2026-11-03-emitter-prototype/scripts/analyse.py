"""Emitter campaign: per run the convergence, oscillation, comfort, supply-temperature, energy and heat-pump figures.

Run name: <house>_<gas|hp>_<emitter>_<jan|oct|year>_<dt>_<variant>[_<tag>], see run_one.sh.
Writes table_all.csv (one row per run) when given a path.

Definitions (all over the whole run unless stated):
- hBel / dhBel: hours and kelvin-hours of the air temperature below 19.5 degC (the comfort set point 20 degC - 0.5 K; the
  energy manager's raise is not counted); hBel_hs / dhBel_hs / min_hs / p5_hs: the same in the heating season only.
- dhAbv: kelvin-hours above the set point + 0.5 K in the heating season.
- Tair_hs / Top_hs: mean air / operative temperature in the heating season; operative = 0.3 air + 0.7 surface (ISO 13790 C.12).
- frc: forced steps (the simulator's pass limit reached); frcV: forced steps where the valve still moved on the last pass.
- G50/G90/G99: loop gain samples -d(u_P)/d(u) between consecutive passes (P-valve runs); > 1 means the plain iteration
  would oscillate, the secant step is what makes it converge.
- closures_per_day: valve open -> shut transitions per heating-season day; u_swing_h: mean over the hours of the heating
  season of (max - min) of the opening within the hour; du95: 95th percentile of the step-to-step change of the opening;
  revs_per_day: reversals per day of the opening's direction among step changes above 0.02.
- offCtl: median air - set point while the valve is between 2 % and 98 % open; u50: median opening in the heating season.
- dd_*: on the design day of the run, the day with the coldest daily mean outside temperature: Tout, the heating curve's
  set supply (mean), the circuit's supply while water flows (mean and max), the expected design-day supply of the
  derived curve at -7 degC.
- hSupLow / dhSupLow: hours and kelvin-hours in the heating season of the circuit's supply below the curve's set supply - 2 K.
- hCapShort / capShort_kWh: hours, and energy, where the EN 442 law at the full design flow, the real supply and the room's
  start-of-step temperature gives less than the building's ideal demand (heating season).
- Gen_kWh: gas demand for space heating (gas), electricity for space heating (heat pump). Qgen_kWh: generator heat for
  space heating. eff: Qgen / Gen (boiler efficiency or SCOP of space heating). rod%: share of space-heating electricity
  in steps where hplib runs its heating rod alone (COP <= 1); hRod: hours of that.
"""

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path("WORK_DIR/emitter-runs/runs")
EXPECTED = {("jan", 60): 10080, ("jan", 900): 672, ("jan", 3600): 168, ("oct", 60): 10080, ("oct", 900): 672,
            ("oct", 3600): 168, ("year", 900): 35040, ("year", 3600): 8760}
LOADS_W = {"02.001": 16269.9, "02.002": 6030.21, "02.003": 3596.19, "06.001": 11790.12, "06.002": 5804.5, "06.003": 3785.6,
           "12.001": 4475.1}
DESIGN = {"r70": (70.0, 55.0, 1.3), "r70o": (70.0, 55.0, 1.3), "r55": (55.0, 45.0, 1.2), "f35": (35.0, 28.0, 1.1)}
CP = 4180.0


def emitter_of(house: str, emitter: str) -> dict:
    """Return the emitter's rating, design point, exponent and design flow for a run."""
    t_s, t_r, n = DESIGN[emitter]
    q_n = LOADS_W[house.split(".")[0] + ".001"] if emitter == "r70o" else LOADS_W[house]
    lmtd = ((t_s - 20) - (t_r - 20)) / math.log((t_s - 20) / (t_r - 20))
    return {"q_n": q_n, "t_s": t_s, "t_r": t_r, "n": n, "k": q_n / lmtd**n, "m_d": q_n / (CP * (t_s - t_r)),
            "ratio": LOADS_W[house] / q_n}


def law_capacity(em: dict, t_sup: np.ndarray, t_room: np.ndarray) -> np.ndarray:
    """Return the EN 442 heat at the full design flow, vectorised (Newton on ln u as in the prototype), W."""
    theta = np.asarray(t_sup - t_room, dtype=float)
    out = np.zeros_like(theta)
    ok = theta > 1e-6
    th = theta[ok]
    c = em["m_d"] * CP
    n = em["n"]
    log_r = np.log(em["k"] * th ** (n - 1) / c)
    u = np.exp(log_r)
    for _ in range(30):
        ome = -np.expm1(-u)
        f = n * np.log(u) + (1 - n) * np.log(ome) - log_r
        df = n + (1 - n) * u * np.exp(-u) / ome
        u = u * np.exp(-np.clip(f / df, -2, 2))
    out[ok] = c * th * (-np.expm1(-u))
    return out


def passes_of(log: str):
    """Return the (opening, proportional opening) of every free pass in a step's log (P-valve runs)."""
    return [tuple(float(x) for x in p.split("/")) for p in log.split(";") if p]


def loop_gain(logs) -> np.ndarray:
    """Return the samples of G = -d(u_P)/d(u) from consecutive passes where both u_P lie inside the band."""
    gains = []
    for p in logs:
        for j in range(1, len(p) - 1):
            du = p[j][0] - p[j - 1][0]
            dup = p[j + 1][1] - p[j][1]
            if abs(du) > 1e-3 and 0.0 < p[j + 1][1] < 1.0 and 0.0 < p[j][1] < 1.0:
                gains.append(-dup / du)
    return np.array(gains)


def col(f: pd.DataFrame, name: str) -> pd.Series:
    """Return a column as floats."""
    return f[name].astype(float)


def analyse(name: str) -> dict:
    """Return one run's row."""
    parts = name.split("_")
    house, gen, emitter, period, dt, variant = parts[:6]
    tag = parts[6] if len(parts) > 6 else ""
    dt = int(dt)
    hours = dt / 3600
    em = emitter_of(house, emitter)
    f = pd.read_csv(BASE / name / "q1_steps.csv.gz", keep_default_na=False)
    wall, cpu, total_passes, load1 = (float(x) for x in (BASE / name / "loop_time.txt").read_text().split())
    newton = (BASE / name / "newton.txt").read_text().split() if (BASE / name / "newton.txt").exists() else ["0", "0"]
    air = col(f, "Building.TemperatureIndoorAir")
    surface = col(f, "Building.TemperatureInternalSurface")
    operative = 0.3 * air + 0.7 * surface
    t_set = 20.0 + col(f, "L2EMSElectricityController.BuildingTemperatureModifierInKelvin")
    season = col(f, "HeatingCurveController.HeatingSeason") > 0.5
    # underheating against the comfort set point 20 degC (not the energy manager's raise, which is storage, not comfort)
    below = (19.5 - air).clip(lower=0)
    above = (air - (t_set + 0.5)).clip(lower=0)
    q_del = col(f, "HeatDistributionSystem.ThermalPowerDelivered")
    supply = col(f, "HeatDistributionSystem.WaterTemperatureInlet")
    flow = col(f, "HeatDistributionSystem.WaterMassFlowHDS")
    curve = col(f, "HeatingCurveController.SpaceHeatingSupplyTemperatureSetInCelsius")
    demand = col(f, "Building.TheoreticalThermalBuildingDemand")
    room_start = col(f, "Building.TemperatureIndoorAirAtStartOfStepInCelsius")
    t_day = col(f, "Weather.DailyAverageOutsideTemperatures")
    forced = f["forced"].astype(str).str.lower() == "true"
    passes = f["passes"].astype(int)
    row = {
        "run": name, "house": house, "gen": gen, "emitter": emitter, "period": period, "dt": dt, "variant": variant, "tag": tag,
        "status": "ok" if len(f) == EXPECTED[(period, dt)] else f"CRASH@{len(f)}",
        "wall_s": wall, "cpu_s": cpu, "load1": load1, "ms_per_step": 1000 * wall / len(f),
        "pmean": passes.mean(), "p95": float(np.percentile(passes, 95)), "pmax": int(passes.max()), "frc": int(forced.sum()),
        "newton_per_call": float(newton[1]) / max(float(newton[0]), 1.0),
        "hBel": float((below > 0).sum() * hours), "dhBel": float(below.sum() * hours),
        "hBel_hs": float(((below > 0) & season).sum() * hours), "dhBel_hs": float((below * season).sum() * hours),
        "p5_hs": float(np.percentile(air[season], 5)) if season.any() else np.nan,
        "min_hs": float(air[season].min()) if season.any() else np.nan,
        "dhAbv": float((above * season).sum() * hours),
        "min": air.min(), "p5": float(np.percentile(air, 5)), "p50": float(np.percentile(air, 50)),
        "Tair_hs": float(air[season].mean()) if season.any() else np.nan,
        "Top_hs": float(operative[season].mean()) if season.any() else np.nan,
        "Qdel_kWh": float(q_del.sum() * hours / 1000),
    }
    # design day: the coldest daily mean of the run
    day = np.arange(len(f)) * dt // 86400
    daily = t_day.groupby(day).mean()
    dday = int(daily.idxmin())
    on_day = day == dday
    flowing = on_day & (flow > 1e-6)
    row.update({
        "dd_Tout": float(daily.min()),
        "dd_curve": float(curve[on_day].mean()),
        "dd_sup": float(supply[flowing].mean()) if flowing.any() else np.nan,
        "dd_supmax": float(supply[on_day].max()),
        "dd_expected": 20 + min(em["ratio"], 9.9) ** (1 / em["n"]) * (em["t_s"] - 20) if variant != "today" else em["t_s"],
        "dd_air_min": float(air[on_day].min()),
    })
    low = season & (supply < curve - 2.0)
    row["hSupLow"] = float(low.sum() * hours)
    row["dhSupLow"] = float(((curve - 2.0 - supply).clip(lower=0) * season).sum() * hours)
    capacity = law_capacity(em, supply.to_numpy(), room_start.to_numpy())
    short = season & (demand > capacity + 1.0)
    row["hCapShort"] = float(short.sum() * hours)
    row["capShort_kWh"] = float(((demand - capacity).clip(lower=0) * short).sum() * hours / 1000)
    if gen == "hp":
        p_el = col(f, "MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH")
        p_th = col(f, "MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH")
        cop = col(f, "MoreAdvancedHeatPumpHPLib.COP")
        rod = (cop <= 1.0001) & (p_el > 0)
        row["Gen_kWh"] = float(p_el.sum() * hours / 1000)
        row["Qgen_kWh"] = float(p_th.sum() * hours / 1000)
        row["rod%"] = float(100 * p_el[rod].sum() / max(p_el.sum(), 1e-9))
        row["hRod"] = float(rod.sum() * hours)
        row["hp_out_max"] = float(col(f, "MoreAdvancedHeatPumpHPLib.TemperatureOutputSH")[p_el > 0].max()) if (p_el > 0).any() else np.nan
    else:
        row["Gen_kWh"] = float(col(f, "CondensingGasBoiler.EnergyDemandSh").sum() / 1000)
        row["Qgen_kWh"] = float(col(f, "CondensingGasBoiler.ThermalOutputPowerSh").sum() * hours / 1000)
        row["rod%"] = np.nan
        row["hRod"] = np.nan
        row["hp_out_max"] = np.nan
    row["eff"] = row["Qgen_kWh"] / row["Gen_kWh"] if row["Gen_kWh"] > 0 else np.nan
    if variant.startswith("pv"):
        u_valve = col(f, "HeatDistributionController.ValveOpening")
        controlled = season & (u_valve > 0.02) & (u_valve < 0.98)
        row["offCtl"] = float(np.median(air[controlled] - t_set[controlled])) if controlled.sum() > 10 else np.nan
        row["u50"] = float(np.median(u_valve[season])) if season.any() else np.nan
        row["u_full%"] = float(100 * (u_valve[season] >= 0.999).mean()) if season.any() else np.nan
        logs = f["thermostat_decisions"].astype(str).map(passes_of)
        last_change = logs.map(lambda p: abs(p[-1][0] - p[-2][0]) if len(p) >= 2 else 0.0)
        row["frcV"] = int((forced & (last_change > 1e-3)).sum())
        g = loop_gain(logs)
        if len(g) >= 5:
            row.update({"G50": np.percentile(g, 50), "G90": np.percentile(g, 90), "G99": np.percentile(g, 99)})
        # step-to-step swing of the converged opening: the oscillation of the valve across steps
        du = u_valve.diff().abs()[season]
        row["du95"] = float(np.percentile(du.dropna(), 95)) if len(du.dropna()) else np.nan
        sign = np.sign(u_valve.diff().where(lambda s: s.abs() > 0.02).dropna())
        row["revs_per_day"] = float((sign.diff().abs() > 0).sum() / (len(f) * hours / 24))
        # valve closures (open -> shut) per heating-season day, and the mean hourly swing (max - min) of the opening
        shut = (u_valve <= 0) & (u_valve.shift(1) > 0) & season
        season_days = max(season.sum() * hours / 24, 1e-9)
        row["closures_per_day"] = float(shut.sum() / season_days)
        hour = np.arange(len(f)) * dt // 3600
        swing = u_valve[season].groupby(hour[season.to_numpy()]).agg(lambda s: s.max() - s.min())
        row["u_swing_h"] = float(swing.mean()) if len(swing) else np.nan
    return row


def main() -> None:
    names = sorted(p.name for p in BASE.iterdir() if (p / "q1_steps.csv.gz").exists() and (p / "loop_time.txt").exists())
    df = pd.DataFrame([analyse(n) for n in names]).set_index("run")
    for c in ("Qdel_kWh", "Gen_kWh", "wall_s"):
        vals = []
        for r in df.index:
            h, g, e, p, dt, v, t = df.loc[r, ["house", "gen", "emitter", "period", "dt", "variant", "tag"]]
            ref = f"{h}_{g}_{e}_{p}_{dt}_base" + (f"_{t}" if t else "")
            vals.append(100 * (df.loc[r, c] / df.loc[ref, c] - 1) if ref in df.index and df.loc[ref, c] > 0 else np.nan)
        df[c.split("_")[0] + "%base"] = vals
    if len(sys.argv) > 1:
        df.round(4).to_csv(sys.argv[1])
    pd.set_option("display.width", 400)
    pd.set_option("display.max_rows", 1000)
    pd.set_option("display.max_columns", 80)
    print(df.drop(columns=["house", "gen", "emitter", "period", "dt", "variant", "tag"]).round(2).to_string())


if __name__ == "__main__":
    main()

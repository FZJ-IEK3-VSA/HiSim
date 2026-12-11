"""Condense table_all.csv and decompose.csv into the markdown tables of the report (written to scripts/summary.md)."""

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("WORK_DIR/emitter-runs")
ALL = pd.read_csv(ROOT / "table_all.csv", index_col=0, dtype={"house": str, "tag": str}, keep_default_na=True)
ALL["tag"] = ALL["tag"].fillna("")
d = ALL[ALL["tag"] == ""]
out = []


def md(df: pd.DataFrame, fmt: str = "{:.2f}") -> str:
    """Return a markdown table of a frame (index included)."""
    df = df.reset_index()
    lines = ["| " + " | ".join(str(c) for c in df.columns) + " |", "|" + "|".join("---" for _ in df.columns) + "|"]
    for _, r in df.iterrows():
        cells = []
        for v in r:
            if isinstance(v, (float, np.floating)):
                cells.append("" if np.isnan(v) else fmt.format(v))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def section(title: str, df: pd.DataFrame, fmt: str = "{:.2f}") -> None:
    """Append a titled table."""
    out.append(f"\n### {title}\n")
    out.append(md(df, fmt))


# --- Q1 ---------------------------------------------------------------------------------------------------------------
w = d[d["period"] != "year"]


def q1(x: pd.DataFrame) -> pd.Series:
    """Return the convergence figures of a group of week runs."""
    return pd.Series({"runs": len(x), "passes mean": x["pmean"].mean(), "passes max": x["pmax"].max(),
                      "valve-moving forced steps (sum)": x["frcV"].sum(), "(max per week)": x["frcV"].max(),
                      "G50": x["G50"].median(), "G90": x["G90"].median(), "closures per day": x["closures_per_day"].mean(),
                      "hourly swing": x["u_swing_h"].mean(), "min air degC": x["min"].min()})


pv = w[w["variant"] == "pv"]
section("Q1: P-valve pv2h (band 2 K, EMS raise latched) per emitter, generator and step, jan + oct weeks of all houses",
        pv.groupby(["emitter", "gen", "dt"]).apply(q1, include_groups=False))
base = w[w["variant"] == "base"]
section("Q1: passes per step, ideal delivery (base) against the P-valve",
        pd.DataFrame({"base": base.groupby(["gen", "dt"])["pmean"].mean(), "pv": pv.groupby(["gen", "dt"])["pmean"].mean()}))
nl = ALL[(ALL["tag"] == "nolatch") & (ALL["variant"] == "pv")]
lat = pv[pv["gen"] == "hp"]
out.append(f"\nEMS raise read on every pass (unlatched) against latched, heat-pump P-valve weeks: valve-moving forced steps "
           f"{nl['frcV'].sum():.0f} -> {lat['frcV'].sum():.0f}; lowest air temperature {nl['min'].min():.2f} -> {lat['min'].min():.2f} degC.")

bands = w[(w["dt"] == 60) & w["variant"].isin(["pvb1", "pvb15", "pvc", "pv"])]
bands = bands[bands["emitter"].isin(["r70o", "r70", "f35"])]
section("Q1 band study at 60 s (jan + oct): pvb1 = 1 K, pvb15 = 1.5 K, pvc = 2 K centred, pv = 2 K closing 0.5 K above",
        bands.groupby(["gen", "variant"]).apply(q1, include_groups=False))

# --- Q2 -------------------------------------------------------------------------------------------------------------
y = d[d["period"] == "year"]


def get(h, g, e, v, c):
    """Return one value of a year run, NaN if absent."""
    r = y[(y["house"] == h) & (y["gen"] == g) & (y["emitter"] == e) & (y["variant"] == v)]
    return float(r[c].iloc[0]) if len(r) else np.nan


rows = []
for h in ["02.002", "02.003", "06.002", "06.003"]:
    for g, ems in [("gas", ["r70o", "r55", "r70"]), ("hp", ["r70o", "r55", "f35", "r70"])]:
        for e in ems:
            rows.append({"house": h, "gen": g, "emitter": e,
                         "expected degC": get(h, g, e, "base", "dd_expected"), "curve degC": get(h, g, e, "base", "dd_curve"),
                         "reached degC": get(h, g, e, "pv", "dd_sup") if e != "r70" else get(h, g, e, "base", "dd_sup"),
                         "Qdel base kWh": get(h, g, e, "base", "Qdel_kWh"), "Gen base kWh": get(h, g, e, "base", "Gen_kWh"),
                         "Gen pv kWh": get(h, g, e, "pv", "Gen_kWh"), "Gen pvpi kWh": get(h, g, e, "pvpi", "Gen_kWh"),
                         "eff base": get(h, g, e, "base", "eff"), "eff pv": get(h, g, e, "pv", "eff"),
                         "h<19.5 pv": get(h, g, e, "pv", "hBel_hs"), "Kh<19.5 pv": get(h, g, e, "pv", "dhBel_hs"),
                         "h<19.5 pvpi": get(h, g, e, "pvpi", "hBel_hs"),
                         "min pv": get(h, g, e, "pv", "min_hs"), "p5 pv": get(h, g, e, "pv", "p5_hs")})
section("Q2 case A, full year at 900 s (design day = coldest daily mean, -4.0 degC; r70 = today's 70/55 sized to the house, "
        "ideal delivery; eff = boiler efficiency or heat-pump SCOP; h/Kh/min/p5 in the heating season)",
        pd.DataFrame(rows).set_index(["house", "gen", "emitter"]))

rows = []
for h, g, e in [("02.001", "hp", "r70"), ("06.001", "hp", "r70"), ("02.001", "gas", "r70"), ("06.001", "gas", "r70"),
                ("12.001", "hp", "f35")]:
    for v in ["base", "pv", "pvsb", "pvpi"]:
        if np.isnan(get(h, g, e, v, "Qdel_kWh")):
            continue
        rows.append({"house": h, "gen": g, "emitter": e, "variant": v, "curve degC": get(h, g, e, v, "dd_curve"),
                     "reached degC": get(h, g, e, v, "dd_sup"), "hp outlet max degC": get(h, g, e, v, "hp_out_max"),
                     "Qdel kWh": get(h, g, e, v, "Qdel_kWh"), "Gen kWh": get(h, g, e, v, "Gen_kWh"), "eff": get(h, g, e, v, "eff"),
                     "rod %": get(h, g, e, v, "rod%"), "rod h": get(h, g, e, v, "hRod"),
                     "h<19.5": get(h, g, e, v, "hBel_hs"), "Kh<19.5": get(h, g, e, v, "dhBel_hs"), "min": get(h, g, e, v, "min_hs"),
                     "p5": get(h, g, e, v, "p5_hs"), "supply<curve-2K h": get(h, g, e, v, "hSupLow"),
                     "law<demand h": get(h, g, e, v, "hCapShort"), "valve-moving forced": get(h, g, e, v, "frcV")})
section("Q2 cases B and C, full year at 900 s", pd.DataFrame(rows).set_index(["house", "gen", "emitter", "variant"]))

wb = w[w["house"].isin(["02.001", "06.001"]) & (w["gen"] == "hp") & (w["period"] == "jan") & w["variant"].isin(["base", "pv"])]
section("Q2 case B, January week (heat pump on 70/55 radiators, own load)",
        wb.set_index(["house", "dt", "variant"]).sort_index()[["dd_curve", "dd_sup", "dd_supmax", "hp_out_max", "eff", "rod%", "hBel_hs",
                                                                "min_hs", "p5_hs"]])

# --- Q3 -------------------------------------------------------------------------------------------------------------
dec = pd.read_csv(ROOT / "decompose.csv", dtype={"house": str})
keep = ["pv", "pvair", "pvc", "pvcair", "pv0", "pv0air", "cap", "pvexp", "pvpi", "pvpiair", "pvA", "pvpiA", "pvpiairA", "pvsurf",
        "pvpisurfA", "pvsb"]
dec = dec[dec["variant"].isin(keep)]
section("Q3 yearly extra heat against ideal delivery, decomposed (% of the ideal-delivery heat; 900 s)",
        dec.set_index(["house", "gen", "emitter", "variant"])[["Q_base_kWh", "dQ%", "band%", "node%", "vent%", "resid%", "dTair_K",
                                                                "Top_hs", "Top_hs_base"]])
summ = dec.groupby("variant")["dQ%"].agg(["count", "min", "median", "max"])
section("Q3 range of the extra heat per variant over all cases", summ.loc[[v for v in keep if v in summ.index]])

# --- Q4 -------------------------------------------------------------------------------------------------------------
rt = ALL[ALL["tag"].isin(["r1", "r2", "r3"])]
if len(rt):
    g = rt.groupby(["house", "gen", "emitter", "period", "dt", "variant"])["wall_s"].agg(["median", "min", "max", "count"])
    med = g["median"].unstack("variant")
    for v in ("pv", "pvpi"):
        med[f"{v}/base"] = med[v] / med["base"]
    section("Q4 loop wall time, s (median of 3 serial repeats) and ratio to ideal delivery", med)
    for (period, dt), gg in med.groupby(level=["period", "dt"]):
        for v in ("pv", "pvpi"):
            r = gg[f"{v}/base"].dropna()
            out.append(f"- {period} {dt} s, {v}: x{np.exp(np.log(r).mean()):.2f} (range {r.min():.2f}-{r.max():.2f})")
    pas = rt.groupby(["dt", "variant"])["pmean"].mean().unstack("variant")
    section("Q4 mean passes per step in the runtime set", pas)

(ROOT / "scripts" / "summary.md").write_text("\n".join(out) + "\n")
print("\n".join(out))

"""Condense table_er89_de.csv into the markdown tables of README_de.md (printed; written to scripts/summary_de.md)."""

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("WORK_DIR/er89-measure")
T = pd.read_csv(ROOT / "table_er89_de.csv", index_col=0, dtype={"house": str})
ORDER = ["pvnl", "pvlat", "pvh2000", "pvd1", "pvd2", "pve", "pvenh", "pvef"]
out = []


def md(df: pd.DataFrame) -> str:
    """Return a markdown table of a frame (index included)."""
    df = df.reset_index()
    lines = ["| " + " | ".join(str(c) for c in df.columns) + " |", "|" + "|".join("---" for _ in df.columns) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c, v in zip(df.columns, r):
            if isinstance(v, (float, np.floating)):
                cells.append("" if np.isnan(v) else (f"{v:.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:.2f}"))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def agg(x: pd.DataFrame) -> pd.Series:
    """Return the figures of a group of runs."""
    pv = x["pv_kWh"].sum()
    sc = x["selfcons_kWh"].sum()
    hpr = x["hp_el_raise_kWh"].sum()
    return pd.Series({
        "runs": len(x), "crashed": int((x["status"] != "ok").sum()),
        "valve-moving forced": x["frcV"].sum(), "forced": x["frc"].sum(),
        "raise-switching steps": x["raise_flip_steps"].sum(), "of them forced": x["raise_flip_forced"].sum(),
        "of them after pass 1 (cycles)": x["raise_cycle_steps"].sum(), "cycles forced": x["raise_cycle_forced"].sum(),
        "forced without switching": x["frc_noflip"].sum(), "HP starts": x["hp_starts"].sum(),
        "lowest air degC": x["min"].min(), "h below 19.5": x["hBel"].sum(), "passes": x["pmean"].mean(),
        "loop wall s": x["wall_s"].sum(), "raise h": x["raise_h"].sum(), "raise toggles": x["raise_toggles"].sum(),
        "PV kWh": pv, "self-cons kWh": sc, "self-cons %": 100 * sc / pv if pv > 0 else np.nan,
        "import kWh": x["import_kWh"].sum(), "HP el kWh": x["hp_el_kWh"].sum(), "HP el raised kWh": hpr,
        "of it PV kWh": x["hp_pv_raise_kWh"].sum(), "PV share %": 100 * x["hp_pv_raise_kWh"].sum() / hpr if hpr > 0 else np.nan,
        "import raised kWh": x["import_raise_kWh"].sum(),
    })


def ordered(df: pd.DataFrame) -> pd.DataFrame:
    """Return the frame with its variant index in ORDER."""
    return df.loc[[v for v in ORDER if v in df.index]]


w = T[T["period"] != "year"]
out.append("### Weeks (jan + oct, 60 + 900 s, 15 house/emitter pairs)\n")
out.append(md(ordered(w.groupby("variant").apply(agg, include_groups=False))))
for dt in (60, 900):
    out.append(f"\n### Weeks at {dt} s\n")
    out.append(md(ordered(w[w["dt"] == dt].groupby("variant").apply(agg, include_groups=False))))
out.append("\n### Weeks: valve-moving forced steps per emitter\n")
out.append(md(w.pivot_table(index="emitter", columns="variant", values="frcV", aggfunc="sum")[[v for v in ORDER if v in w["variant"].unique()]]))
out.append("\n### Weeks: forced steps per emitter\n")
out.append(md(w.pivot_table(index="emitter", columns="variant", values="frc", aggfunc="sum")[[v for v in ORDER if v in w["variant"].unique()]]))
y = T[T["period"] == "year"]
if len(y):
    out.append("\n### Year 2021 at 900 s (02.002 r70o, 06.003 r70o, 12.001 f35)\n")
    out.append(md(ordered(y.groupby("variant").apply(agg, include_groups=False))))
    out.append("\n### Year 2021 at 900 s per house\n")
    cols = ["frcV", "frc", "raise_flip_steps", "frc_noflip", "hp_starts", "min", "hBel", "raise_h", "selfcons_kWh", "selfcons_pct",
            "import_kWh", "hp_el_kWh", "hp_el_raise_kWh", "hp_pv_raise_kWh", "wall_s"]
    yy = y.copy()
    yy["v"] = pd.Categorical(yy["variant"], ORDER)
    out.append(md(yy.sort_values(["house", "v"]).set_index(["house", "emitter", "variant"])[cols]))
text = "\n".join(out)
(ROOT / "scripts" / "summary_de.md").write_text(text + "\n")
print(text)

"""Condense table_er89.csv into the markdown tables of the README (printed; written to scripts/summary.md)."""

from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("WORK_DIR/er89-measure")
T = pd.read_csv(ROOT / "table_er89.csv", index_col=0, dtype={"house": str})
ORDER = ["pvnl", "pvlat", "pvh200", "pvh500", "pvh1000", "pvh2000", "pvhp1000", "pvhp2000"]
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
    return pd.Series({
        "runs": len(x), "crashed": int((x["status"] != "ok").sum()),
        "valve-moving forced steps": x["frcV"].sum(), "forced steps": x["frc"].sum(),
        "steps with raise switching between passes": x["raise_flip_steps"].sum(), "of them forced": x["raise_flip_forced"].sum(),
        "lowest air degC": x["min"].min(), "h below 19.5 degC": x["hBel"].sum(), "passes mean": x["pmean"].mean(),
        "loop wall s": x["wall_s"].sum(), "raise h": x["raise_h"].sum(), "raise toggles": x["raise_toggles"].sum(),
        "export kWh": x["export_kWh"].sum(), "import kWh": x["import_kWh"].sum(), "HP el kWh": x["hp_el_kWh"].sum(),
        "HP el while raised kWh": x["hp_el_raise_kWh"].sum(), "HP el from PV kWh": x["hp_from_pv_kWh"].sum(),
    })


def ordered(df: pd.DataFrame) -> pd.DataFrame:
    """Return the frame with its variant index in ORDER."""
    return df.loc[[v for v in ORDER if v in df.index]]


w = T[T["period"] != "year"]
out.append("### Weeks (jan + oct, 60 + 900 s, 15 house/emitter pairs, heat pump, P-valve band 2 K)\n")
out.append(md(ordered(w.groupby("variant").apply(agg, include_groups=False))))
for dt in (60, 900):
    out.append(f"\n### Weeks at {dt} s\n")
    out.append(md(ordered(w[w["dt"] == dt].groupby("variant").apply(agg, include_groups=False))))
out.append("\n### Weeks: valve-moving forced steps per emitter\n")
out.append(md(w.pivot_table(index="emitter", columns="variant", values="frcV", aggfunc="sum")[[v for v in ORDER if v in w["variant"].unique()]]))
y = T[T["period"] == "year"]
if len(y):
    out.append("\n### Year 2021 at 900 s (02.002 r70o, 06.003 r70o, 12.001 f35)\n")
    out.append(md(ordered(y.groupby("variant").apply(agg, include_groups=False))))
    out.append("\n### Year 2021 at 900 s per house\n")
    cols = ["frcV", "frc", "raise_flip_steps", "min", "hBel", "raise_h", "export_kWh", "import_kWh", "hp_el_kWh", "hp_el_raise_kWh", "hp_from_pv_kWh", "wall_s"]
    yy = y.set_index(["house", "emitter", "variant"])[cols].sort_index()
    out.append(md(yy))
text = "\n".join(out) + "\n"
(ROOT / "scripts" / "summary.md").write_text(text)
print(text)

"""How well the held fraction lands the buffer on its target, per M4 run above 600 s."""
import pathlib, numpy as np, pandas as pd
R = pathlib.Path("WORK_DIR/m4-runs/runs")
for t in ("heatpump_building_sizer", "heatpump_building_sizer_hp70", "gas_building_sizer"):
    for dt in (900, 1800, 3600):
        w = R / f"M4_{t}_{dt}"
        if not (w / "key_columns.csv.gz").exists(): continue
        fr = pd.read_csv(w / "key_columns.csv.gz", index_col=0)
        forced = np.load(w / "forced.npy"); passes = np.load(w / "passes.npy")
        col = lambda frag: fr[[c for c in fr.columns if frag in c][0]].to_numpy()
        tend = col("SimpleHotWaterStorage - WaterTemperatureAtEndOfStepInCelsius")
        tgt = col("TargetTemperatureShInCelsius")
        r = col("PartLoadRatioRunSh")
        heat = col("ThermalOutputPowerSH") if "heatpump" in t else col("ThermalOutputPowerSh")
        dev = tend - tgt
        run = r > 0
        frac = run & (r < 0.999)
        full = run & (r >= 0.999)
        on_target = frac & (np.abs(dev - 0.025) <= 0.1)
        over_frac = frac & (dev > 0.5)
        under_frac = frac & (dev < -0.5)
        over_full = full & (dev > 0.5)
        hk = heat * dt / 3.6e6
        print(f"{t} {dt}s: running {run.sum()}, fraction<1 {frac.sum()} (on target ±0.1 K {on_target.sum()}, >0.5 K over {over_frac.sum()}, >0.5 K under {under_frac.sum()}),"
              f" whole step {full.sum()} (ending >0.5 K above target {over_full.sum()}, of them forced {(over_full & forced).sum()}, heat {hk[over_full].sum():.0f} kWh of {hk.sum():.0f};"
              f" >5 K above {(full & (dev > 5)).sum()}), max end-target {dev[run].max():.1f} K, buffer max {tend.max():.1f} °C,"
              f" mean passes running {passes[run].mean():.1f} / not {passes[~run].mean():.1f}")

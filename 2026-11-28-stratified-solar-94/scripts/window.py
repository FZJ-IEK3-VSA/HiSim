"""Totals of runs over a common window [2019-01-01, 2019-12-31). Usage: window.py label [label ...]."""
import sys
from pathlib import Path

import pandas as pd

RES = Path("WORK_DIR/stratified-solar-94/results")
for label in sys.argv[1:]:
    f = pd.read_pickle(RES / label / "columns.pkl")
    f = f[f.index < pd.Timestamp("2019-12-31")]
    dt_s = (f.index[1] - f.index[0]).total_seconds()
    k = dt_s / 3600 / 1000
    d = "DHWStorage - "
    b = f[d + "ThermalPowerFromHeatGenerator [Heating - W]"]
    c = f[d + "ThermalPowerFromSecondaryHeatGenerator [Heating - W]"]
    tap = f[d + "ThermalPowerConsumptionDHW [Heating - W]"]
    loss = f[d + "HeatToHeatedZoneInWatt [Heating - W]"] + f[d + "HeatLossInWatt [Heating - W]"]
    hp = "MoreAdvancedHeatPumpHPLib - "
    dhw = f[hp + "OnOffStateHeatpump [Any - -]"] == 2
    el = (f[hp + "ElectricalInputPowerDHW [Electricity - W]"] + f[hp + "ElectricalInputPowerHeatingRod [Electricity - W]"].where(dhw, 0)).sum() * k
    inlet = f[d + "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius [Temperature - °C]"]
    stored = f[d + "ThermalEnergyIncreaseInStorage [Heating - Wh]"]
    resid = ((b + c - tap - loss) * dt_s / 3600 - stored).abs().max()
    print(f"{label}: dt {dt_s:.0f} s, collector {c.sum()*k:.1f}, backup {b.sum()*k:.1f}, HP el {el:.1f}, tap {tap.sum()*k:.1f}, "
          f"unmet {f[d + 'ThermalEnergyUnmetDHWInWattHour [Heating - Wh]'].sum()/1000:.2f}, loss {loss.sum()*k:.1f}, "
          f"pump el {f['SolarThermalSystem - ElectricityConsumptionOutput [Electricity - W]'].sum()*k:.1f}, "
          f"inlet {(inlet*c).sum()/c.sum():.1f} degC, share {c.sum()/(c.sum()+b.sum()):.3f}, max |residual| {resid:.2e} Wh")

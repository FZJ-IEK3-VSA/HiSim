import sys, pandas as pd
sys.path.insert(0, "WORK_DIR/stratified-substep/scripts")
from analyze import col, RES
for label in sys.argv[1:]:
    f = pd.read_pickle(RES / label / "columns.pkl")
    hp = "MoreAdvancedHeatPumpHPLib"
    on = col(f, hp, "OnOffStateHeatpump") == 2
    m = col(f, hp, "MassFlowOutputDHW")[on]; ts = col(f, hp, "TemperatureOutputDHW")[on]; tr = col(f, hp, "TemperatureInputDHW")[on]
    p = col(f, hp, "ThermalOutputPowerDHW")[on]; el = col(f, hp, "ElectricalInputPowerDHW")[on]; rod = col(f, hp, "ElectricalInputPowerHeatingRod")[on]
    print(label, "steps on", on.sum(), "flow mean %.3f min %.3f max %.3f" % (m.mean(), m.min(), m.max()),
          "supply mean %.2f max %.2f" % (ts.mean(), ts.max()), "return mean %.2f" % tr.mean(),
          "P mean %.0f" % p.mean(), "heat/el %.3f" % (p.sum() / (el.sum() + rod.sum())), "rod kWh %.2f" % (rod.sum() * (f.index[1]-f.index[0]).total_seconds()/3.6e6))

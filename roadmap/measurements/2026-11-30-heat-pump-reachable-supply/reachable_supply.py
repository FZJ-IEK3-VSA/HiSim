"""Measure the air/water heat pump's maximal space-heating supply on current main, from the component's own functions.

Read-only: builds hplib's Generic air/water machine (group 1) as MoreAdvancedHeatPumpHPLib does
(hpl.get_parameters + CarnotCopHeatPump), and the SCOP calibration via the component's calibration_of.
No simulation.
"""

import dataclasses

import hplib.hplib as hpl

from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod
from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig

OUTDOOR = [-15.0, -12.0, -10.0, -7.0, -4.0, -2.0, 0.0, 2.0, 7.0]
SIZES_W = [6030.0, 9000.0, 16270.0]
CP = 4180.0
NOMINAL_LIFT_K = 5.0
KEYMARK_MEDIAN = (4.60, 3.39)  # air/water, roadmap/heat_pump_model_rework_spec.md §3


def machine(p_th_set: float, t_ref: float = -7.0) -> CarnotCopHeatPump:
    """Build the preset's machine as the component's __init__ does (model Generic, group 1, flow 52 °C)."""
    params = hpl.get_parameters("Generic", 1, t_ref, 52.0, p_th_set)
    hp = CarnotCopHeatPump(hpl.HeatPump(params))
    hp.delta_t = NOMINAL_LIFT_K
    return hp


def calibration(hp: CarnotCopHeatPump, w35, w55):
    """The component's own SCOP calibration for a stated pair."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config = dataclasses.replace(config, standardized_scop_en14825_w35=w35, standardized_scop_en14825_w55=w55)
    return MoreAdvancedHeatPumpHPLib.calibration_of(config, hp)


def main() -> None:
    hp = machine(16270.0)
    print("hplib Generic group 1 COP plane: p1=%.6f p2=%.6f p3=%.6f p4=%.6f" % (
        hp.hplib_heat_pump.p1_cop, hp.hplib_heat_pump.p2_cop, hp.hplib_heat_pump.p3_cop, hp.hplib_heat_pump.p4_cop))
    slope = -(hp.hplib_heat_pump.p1_cop + hp.hplib_heat_pump.p4_cop) / hp.hplib_heat_pump.p2_cop
    print(f"T_max is linear in the outdoor temperature: slope {slope:.4f} K per K")
    cal = calibration(hp, *KEYMARK_MEDIAN)
    print(f"Keymark-median calibration factors {cal.factors}")
    print()
    print("A. Compressor's maximal outlet (hplib COP-1 line) and the COP there; size-independent")
    print(" T_out_door  T_max   COP_carnot  COP_keymark_median  hplib_P_el_fit/P_th_ref")
    for t in OUTDOOR:
        tmax = hp.maximal_outlet_temperature_in_celsius(t, t)
        cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR, t, tmax)
        print(f" {t:6.1f}    {tmax:6.2f}   {cop:6.3f}      {cop * cal.factor(tmax):6.3f}")
    # the same line for other sizes and another rating temperature, to show it does not move
    for size in SIZES_W:
        for t_ref in (-7.0, -5.0, 0.0):
            other = machine(size, t_ref)
            vals = [other.maximal_outlet_temperature_in_celsius(t, t) for t in (-10.0, -7.0, 2.0)]
            print(f"  size {size:7.0f} W rated at {t_ref:5.1f} °C: T_max(-10, -7, 2) = " + ", ".join(f"{v:.2f}" for v in vals))
    print()
    print("B. Compressor capacity at T_max (hplib P_th, return = T_max - 5 K) and the rod extension at nominal flow")
    for size in SIZES_W:
        hp_s = machine(size)
        rod = BackupHeatingRod(rated_electrical_power_in_watt=min(size, BackupHeatingRod.DEFAULT_LARGEST_RATED_ELECTRICAL_POWER_IN_WATT))
        m_nom = size / (CP * NOMINAL_LIFT_K)
        rod_lift = rod.rated_electrical_power_in_watt / (m_nom * CP)
        print(f" machine {size:.0f} W at A-7/W52 (P_th_ref {hp_s.p_th_ref:.0f} W), rod {rod.rated_electrical_power_in_watt:.0f} W,"
              f" nominal flow {m_nom:.4f} kg/s, rod lift at that flow {rod_lift:.2f} K")
        print("  T_out_door  T_max   P_th(T_max-0.01) W  share of rated   P_th(W35) W   T_max+rod_lift")
        for t in OUTDOOR:
            tmax = hp_s.maximal_outlet_temperature_in_celsius(t, t)
            res = hp_s.simulate(t_in_primary=t, t_in_secondary=tmax - 0.01 - NOMINAL_LIFT_K, t_amb=t, mode=1)
            res35 = hp_s.simulate(t_in_primary=t, t_in_secondary=30.0, t_amb=t, mode=1)
            print(f"  {t:6.1f}    {tmax:6.2f}   {res['P_th']:10.0f}       {res['P_th'] / size:6.2f}"
                  f"        {res35['P_th']:8.0f}     {tmax + rod_lift:6.2f}")
    print()
    print("C. The rod law at the design point: 16270 W machine, -7 °C, nominal flow, required outlets around T_max")
    hp_s = machine(16270.0)
    rod = BackupHeatingRod(rated_electrical_power_in_watt=9000.0)
    m_nom = 16270.0 / (CP * NOMINAL_LIFT_K)
    tmax = hp_s.maximal_outlet_temperature_in_celsius(-7.0, -7.0)
    for required in (55.0, tmax, 58.0, 60.0, 62.0, 65.0, 70.0):
        ret = required - NOMINAL_LIFT_K
        cap = hp_s.simulate(t_in_primary=-7.0, t_in_secondary=ret, t_amb=-7.0, mode=1)["P_th"]
        cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR, -7.0, min(required, tmax))
        out = rod.heating(part_load_ratio=1.0, mass_flow_in_kg_per_second=m_nom, return_temperature_in_celsius=ret,
                          required_outlet_temperature_in_celsius=required, compressor_thermal_capacity_in_watt=cap,
                          compressor_maximal_outlet_temperature_in_celsius=tmax, compressor_cop=cop)
        print(f"  required {required:6.2f} return {ret:6.2f}: compressor {out.compressor_thermal_power_in_watt:7.0f} W"
              f" (cap {cap:6.0f}), rod {out.heating_rod_electrical_power_in_watt:6.0f} W, outlet {out.outlet_temperature_in_celsius:6.2f},"
              f" circuit COP {out.cop:5.2f}")
    print("  return at/above T_max (rod alone): return 58, required 63 ->", end=" ")
    out = rod.heating(part_load_ratio=1.0, mass_flow_in_kg_per_second=m_nom, return_temperature_in_celsius=58.0,
                      required_outlet_temperature_in_celsius=63.0, compressor_thermal_capacity_in_watt=12000.0,
                      compressor_maximal_outlet_temperature_in_celsius=tmax, compressor_cop=2.2)
    print(f"compressor {out.compressor_thermal_power_in_watt:.0f} W, rod {out.heating_rod_electrical_power_in_watt:.0f} W,"
          f" outlet {out.outlet_temperature_in_celsius:.2f}")


def delivered_at_full_load(hp, rod, size, t_out_door, required):
    """Heat the circuit gets at the nominal flow, ratio 1, a 5 K request below `required`, as space_heating shares it."""
    m_nom = size / (CP * NOMINAL_LIFT_K)
    ret = required - NOMINAL_LIFT_K
    tmax = hp.maximal_outlet_temperature_in_celsius(t_out_door, t_out_door)
    cap = hp.simulate(t_in_primary=t_out_door, t_in_secondary=ret, t_amb=t_out_door, mode=1)["P_th"]
    cop = CarnotEfficiencyCop.cop(HeatSourceType.AIR, t_out_door, min(required, tmax))
    out = rod.heating(part_load_ratio=1.0, mass_flow_in_kg_per_second=m_nom, return_temperature_in_celsius=ret,
                      required_outlet_temperature_in_celsius=required, compressor_thermal_capacity_in_watt=cap,
                      compressor_maximal_outlet_temperature_in_celsius=tmax, compressor_cop=cop)
    return out


def outlet_intervals_at_share(hp, rod, size, t_out_door, share):
    """Intervals of required outlets (0.01 K grid, 20-95 degC) at which the circuit gets at least `share` of the rated power."""
    intervals = []
    start = None
    last = None
    for i in range(2000, 9501):
        required = i / 100.0
        ok = delivered_at_full_load(hp, rod, size, t_out_door, required).thermal_power_in_watt >= share * size * (1 - 1e-9)
        if ok and start is None:
            start = required
        if not ok and start is not None:
            intervals.append((start, last))
            start = None
        last = required
    if start is not None:
        intervals.append((start, last))
    return intervals


def fmt(intervals):
    return " + ".join(f"{a:.2f}-{b:.2f}" for a, b in intervals) if intervals else "none"


def section_d():
    print()
    print("D. Required outlets at which the circuit gets the rated power (nominal flow, 5 K request, ratio 1), as space_heating"
          " shares it (capacity_at_outlet at the required outlet, rod only above T_max); 20-95 degC scanned, 95.00 = scan edge")
    for size in SIZES_W:
        hp_s = machine(size)
        rod_none = BackupHeatingRod(rated_electrical_power_in_watt=0.0)
        rod = BackupHeatingRod(rated_electrical_power_in_watt=min(size, BackupHeatingRod.DEFAULT_LARGEST_RATED_ELECTRICAL_POWER_IN_WATT))
        print(f" machine {size:.0f} W, rod {rod.rated_electrical_power_in_watt:.0f} W")
        for t in OUTDOOR:
            tmax = hp_s.maximal_outlet_temperature_in_celsius(t, t)
            print(f"  {t:6.1f} T_max {tmax:6.2f} | compressor alone: {fmt(outlet_intervals_at_share(hp_s, rod_none, size, t, 1.0))}"
                  f" | with rod: {fmt(outlet_intervals_at_share(hp_s, rod, size, t, 1.0))}")

if __name__ == "__main__":
    main()
    section_d()

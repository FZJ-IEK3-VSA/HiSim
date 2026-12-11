"""hplib's generic air/water heat pump (group 1) as HiSim sizes it: COP and thermal power over outlet and outside temperature.

The heat pump is sized at -7 degC outside and a 52 degC outlet to the building's heating load (MoreAdvancedHeatPumpHPLib).
hplib runs its heating rod alone where its fitted COP is <= 1, delivering P_th_ref at COP 1.
"""
import hplib.hplib as hpl

for load in (16269.9, 11790.12):
    par = hpl.get_parameters("Generic", 1, -7, 52, int(load))
    hp = hpl.HeatPump(par)
    hp.delta_t = 5
    print(f"heat pump sized {load:.0f} W at A-7/W52; P_th_ref {par['P_th_h_ref [W]'].iloc[0]:.0f} W")
    print("  T_amb  " + " ".join(f"W{t:>3}" for t in range(35, 81, 5)))
    for t_amb in (-10, -7, -4, 0, 2, 7):
        cells = []
        for t_out in range(35, 81, 5):
            r = hp.simulate(t_in_primary=t_amb, t_in_secondary=t_out - 5, t_amb=t_amb, mode=1, p_th_min=1800)
            rod = "*" if r["COP"] <= 1.0 else " "
            cells.append(f"{r['COP']:.2f}{rod}/{r['P_th']/1000:4.1f}")
        print(f"  {t_amb:>4}  " + " ".join(cells))
    # outlet at which the COP reaches 1, per outside temperature
    for t_amb in (-10, -7, -4, 0, 2, 7):
        t = 30.0
        while t < 100:
            r = hp.simulate(t_in_primary=t_amb, t_in_secondary=t - 5, t_amb=t_amb, mode=1, p_th_min=1800)
            if r["COP"] <= 1.0:
                break
            t += 0.1
        print(f"  rod-only switch at T_amb {t_amb:>4} degC: outlet {t:.1f} degC")

"""Evaluate candidate defrost formulations at the EN 14511 test points and over German TRY years.

Formulations (all return a COP multiplier f_cop and a capacity multiplier f_cap, <= 1):
  eplus_demand : EnergyPlus Coil:Heating:DX demand (on-demand) reverse-cycle defrost (Miller/ORNL correlations)
  eplus_timed  : EnergyPlus timed reverse-cycle defrost (fixed defrost time fraction 0.058333)
  afjei        : Afjei/Wetter/Glass 1997 icing factor (IBPSA wetterAfjei1997), COP only, T only
  oemof        : oemof.thermal factor_icing 0.8 below 2 degC (COP only)
Heat-weighted season average uses degree-hours base 15 degC (heating demand proxy).
"""
import sys
import numpy as np

P_ATM = 101325.0


def p_ws(t):
    """Saturation vapour pressure over water (t>=0) / ice (t<0), Pa (Magnus, Sonntag-type constants)."""
    t = np.asarray(t, float)
    return np.where(t >= 0, 611.2 * np.exp(17.62 * t / (243.12 + t)), 611.2 * np.exp(22.46 * t / (272.62 + t)))


def w_from_rh(t, rh, p=P_ATM):
    pw = rh / 100.0 * p_ws(t)
    return 0.622 * pw / (p - pw)


def w_sat(t, p=P_ATM):
    pw = p_ws(t)
    return 0.622 * pw / (p - pw)


def rh_from_wetbulb(tdb, twb, p=P_ATM):
    # psychrometer equation (ASHRAE), over ice for twb<0
    wsw = w_sat(twb, p)
    if twb >= 0:
        w = ((2501 - 2.326 * twb) * wsw - 1.006 * (tdb - twb)) / (2501 + 1.86 * tdb - 4.186 * twb)
    else:
        w = ((2830 - 0.24 * twb) * wsw - 1.006 * (tdb - twb)) / (2830 + 1.86 * tdb - 2.1 * twb)
    pw = w * p / (0.622 + w)
    return 100 * pw / p_ws(tdb), w


def eplus_demand(t, w, p=P_ATM, t_max=5.0):
    t = np.asarray(t, float)
    t_coil = 0.82 * t - 8.589
    dw = np.maximum(1e-6, w - w_sat(t_coil, p))
    frac = 1.0 / (1.0 + 0.01446 / dw)
    cap = 0.875 * (1 - frac)
    pin = 0.954 * (1 - frac)
    # EnergyPlus also adds defrost heater/EIR energy; for reverse cycle the defrost power uses the
    # defrost EIR curve (default 1 here, i.e. the unit's own power during the defrost time fraction):
    # P_defrost = (Q_cap_rated/1.01667) * EIR_defrost(T) * frac; it is omitted (unit-specific curve).
    # Reverse-cycle defrost as EnergyPlus/OCHRE: heat drawn from the indoor side during defrost and
    # defrost power, both relative to rated capacity (taken equal to the current full-load capacity here)
    # and to a full-load COP of cop_ref (the steady-state COP the multipliers act on).
    q_def = 0.01 * frac * (7.222 - t) / 1.01667          # fraction of capacity
    p_def = 0.1528 * frac / 1.01667                     # defrost power as fraction of capacity (OCHRE constant)
    act = t < t_max
    f_cap = np.where(act, cap - q_def, 1.0)
    # electricity relative to steady state: pin*P + p_def*Q = P*(pin + p_def*COP_ref); COP_ref=3 assumed
    f_pin = np.where(act, pin + p_def * 3.0, 1.0)
    return f_cap / f_pin, f_cap, np.where(act, frac, 0.0)


def eplus_timed(t, w, p=P_ATM, t_max=5.0):
    t = np.asarray(t, float)
    t_coil = 0.82 * t - 8.589
    dw = np.maximum(1e-6, w - w_sat(t_coil, p))
    cap = 0.909 - 107.33 * dw
    pin = 0.90 - 36.45 * dw
    act = t < t_max
    f_cap = np.where(act, cap, 1.0)
    f_pin = np.where(act, pin, 1.0)
    return f_cap / f_pin, f_cap, np.where(act, 0.058333, 0.0)


def afjei(t):
    t = np.asarray(t, float)
    lin = 0.03 - 0.004 * t
    gau = 0.1534 * np.exp(-((t - 0.8869) ** 2) / 26.06)
    return 1 - (gau + np.maximum(1e-5, lin))


def oemof(t):
    return np.where(np.asarray(t) < 2, 0.8, 1.0)


def read_try(path):
    rows = []
    with open(path, encoding="latin-1") as fh:
        lines = fh.readlines()
    start = next(i for i, l in enumerate(lines) if l.split()[:3] == ["RW", "HW", "MM"]) + 2
    hdr = lines[start - 2].split()
    for l in lines[start - 1:]:
        s = l.split()
        if len(s) == len(hdr) and s[0] != "***":
            rows.append(s)
    a = np.array(rows, dtype=float)
    col = {h: i for i, h in enumerate(hdr)}
    return a[:, col["t"]], a[:, col["RF"]], a[:, col["x"]] / 1000.0, a[:, col["p"]] * 100


def main():
    print("== EN 14511 test points (dry/wet bulb) -> RH, and multipliers")
    for tdb, twb in ((7, 6), (2, 1), (-7, -8), (12, 11)):
        rh, w = rh_from_wetbulb(tdb, twb)
        fd = eplus_demand(tdb, w); ft = eplus_timed(tdb, w)
        print(f"  A{tdb:>3}/wb{twb:>3}: RH {rh:5.1f} %  w {w*1000:4.2f} g/kg | E+ demand COPx {float(fd[0]):.3f} capx {float(fd[1]):.3f} "
              f"tfrac {float(fd[2]):.3f} | E+ timed COPx {float(ft[0]):.3f} capx {float(ft[1]):.3f} | Afjei COPx {float(afjei(tdb)):.3f} | oemof {float(oemof(tdb)):.2f}")
    print("== E+ demand defrost COP multiplier grid (rows T, cols RH)")
    rhs = [50, 60, 70, 80, 90, 100]
    print("   T\\RH " + " ".join(f"{r:6d}" for r in rhs))
    for t in (-15, -10, -7, -5, -3, -1, 0, 1, 2, 3, 5, 7):
        print(f"  {t:5d} " + " ".join(f"{float(eplus_demand(t, w_from_rh(t, r))[0]):6.3f}" for r in rhs))
    for path in sys.argv[1:]:
        t, rh, x, p = read_try(path)
        w = x  # TRY 'x' mixing ratio g/kg -> kg/kg
        dh = np.maximum(0, 15 - t)  # heating-weight proxy
        out = {}
        for name, f in (("E+ demand", eplus_demand(t, w, p)[0]), ("E+ timed", eplus_timed(t, w, p)[0]),
                        ("Afjei", afjei(t)), ("oemof 0.8<2C", oemof(t))):
            # seasonal: heat-weighted harmonic -> electricity increase factor
            el_increase = np.sum(dh / f) / np.sum(dh) - 1
            out[name] = el_increase
        frost_hours = np.sum((t < 5) & (eplus_demand(t, w, p)[2] > 0.02))
        name = open(path, encoding="latin-1").readline().split(":")[-1].strip()
        print(f"== {name:14s} mean T {t.mean():5.1f}  mean RH(T<5) {rh[t<5].mean():4.1f}% | extra electricity (heat-weighted): "
              + " ".join(f"{k} {v*100:5.1f}%" for k, v in out.items()) + f" | hours with E+ defrost frac>2%: {frost_hours}")


if __name__ == "__main__":
    main()

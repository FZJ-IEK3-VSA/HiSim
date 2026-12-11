"""Score candidate COP models against the Keymark population prepared in hisim-x2mu.

Usage (from any directory):
  PYTHONPATH=<worktree of origin/main>:WORK_DIR/x2mu/scripts \
  python -I? no: python eval_models.py WORK_DIR/x2mu/all.json <keymark csv dir> out.json

Models (COP only; thermal power from hplib Generic wherever a SCOP is computed):
  hplib_cal     hplib Generic + HiSim's two-anchor SCOP calibration (stored in all.json as 'mean')
  carnot_raw    eta*T_out/(T_out-T_src+d), pooled (eta, d) per group, no calibration
  carnot_cal    carnot_raw + two-anchor SCOP calibration (x2mu prototype)
  carnot_scop   per unit (eta, d) solved so the EN 14825 SCOPs equal the stated W35 and W55 (no factor)
  carnot0_raw   Carnot with d = 0, pooled eta (shows what the offset buys)
  w2h_raw/_cal  when2heat quadratic in lift (Ruhnau et al. 2019), raw / + calibration
  staf_raw/_cal Staffell et al. 2012 quadratic in lift, raw / + calibration
  carnotdf_cal  carnot with a fitted defrost dip on air units, + calibration
Every pl point additionally scored with the EN 14825 Cdh cycling factor (suffix '+cd') where the unit cycles
(CR < 1 from Prated and the declared Pdh).
"""
import csv
import glob
import json
import os
import sys
from multiprocessing import Pool

import numpy as np
from scipy.optimize import least_squares

from compare import POINTS, cop_at, heatpump
from hisim.components.more_advanced_heat_pump_hplib_model import (ScopApplication, ScopCalibration,
                                                                StandardizedSeasonalCop as SSC)

csv.field_size_limit(10**9)
K = 273.15
PL = {"A-7": -7, "A2": 2, "A7": 7, "A12": 12}
CDH_CODE = {-7: "047", 2: "048", 7: "049", 12: "050"}
PDH_KEY = {-7: "pdh_m7", 2: "pdh_2", 7: "pdh_7", 12: "pdh_12"}


def source_of(group, outdoor):
    return outdoor if group == 1 else 0.0


class ShapeHeatPump:
    """hplib Generic for P_th, any COP shape for the COP (P_el = P_th / COP)."""

    def __init__(self, base, shape):
        self.base, self.shape = base, shape
        self.group_id, self.p_th_ref, self.p_el_ref = base.group_id, base.p_th_ref, base.p_el_ref

    def simulate(self, t_in_primary, t_in_secondary, t_amb, mode, p_th_min=0):
        result = dict(self.base.simulate(t_in_primary=t_in_primary, t_in_secondary=t_in_secondary, t_amb=t_amb,
                                         mode=mode, p_th_min=p_th_min))
        cop = max(self.shape(t_in_primary, t_in_secondary + 5.0, t_amb), 1.0001)
        result["COP"] = cop
        result["P_el"] = float(result["P_th"]) / cop
        return result


def carnot(eta, d):
    return lambda src, out, amb: eta * (out + K) / max(out - src + d, 1.0)


def carnot_defrost(eta, d, a, tc, w):
    def f(src, out, amb):
        dip = a * a * np.exp(-((amb - tc) / w) ** 2)
        return eta * (1 - dip) * (out + K) / max(out - src + d, 1.0)
    return f


def quad(c0, c1, c2):
    return lambda src, out, amb: c0 + c1 * (out - src) + c2 * (out - src) ** 2


SHAPES_FIXED = {
    # Ruhnau, Hirth, Praktiknjo 2019, Sci Data 6:189, input/cop/cop_parameters.csv of github.com/oruhnau/when2heat (MIT)
    "w2h": {1: quad(6.08, -0.0941, 0.000464), 2: quad(10.29, -0.2084, 0.001322)},
    # Staffell, Brett, Brandon, Hawkes 2012, Energy Environ. Sci. 5:9291, ASHP / GSHP
    "staf": {1: quad(6.81, -0.121, 0.000630), 2: quad(8.77, -0.150, 0.000734)},
}


def read_cdh(folder):
    """(file, model) -> {'W35': {T: Cdh}, 'W55': {...}} from the raw Keymark exports."""
    out = {}
    for path in glob.glob(os.path.join(folder, "*.csv")):
        name = os.path.basename(path)
        with open(path, encoding="utf-8", errors="replace") as h:
            model = None
            for r in csv.DictReader(h):
                if r.get("varName") == "title":
                    model = r["value"]
                    continue
                var = r.get("varName") or ""
                if model and var.startswith("EN14825_") and r.get("climate") == "3" and r.get("temperature") in ("4", "5"):
                    code = var[8:]
                    for t, c in CDH_CODE.items():
                        if code == c:
                            try:
                                v = float(r["value"].replace(",", "."))
                            except ValueError:
                                continue
                            out.setdefault((name, model), {}).setdefault(
                                "W35" if r["temperature"] == "4" else "W55", {})[t] = v
    return out


def cycling_factor(record, label):
    """EN 14825: COP_bin = COP_full * CR / (Cdh*CR + 1 - Cdh); CR = demand / declared capacity."""
    app = "W35" if label in ("A-7/W34 pl", "A2/W30 pl", "A7/W27 pl", "A12/W24 pl") else "W55"
    t = PL[label.split("/")[0]]
    sec = record[app]
    prated, pdh = sec.get("prated"), sec.get(PDH_KEY[t])
    if not prated or not pdh:
        return 1.0, None
    demand = prated * (t - 16.0) / (-10.0 - 16.0)
    cr = min(demand / pdh, 1.0)
    cdh = record.get("cdh", {}).get(app, {}).get(t, 0.9)
    return cr / (cdh * cr + 1 - cdh), cr


def fit_pooled(units, model_fn, x0):
    xs, ys = [], []
    for v in units:
        for label, outdoor, outlet, _w in POINTS:
            if label in v["points"]:
                xs.append((source_of(v["group"], outdoor), outlet, outdoor))
                ys.append(v["points"][label]["cert"])
    xs, ys = np.array(xs), np.array(ys)

    def residual(p):
        f = model_fn(*p)
        return np.array([f(s, o, a) for s, o, a in xs]) / ys - 1

    return least_squares(residual, x0=x0).x


def solve_scop(hp, w35, w55, x0):
    def residual(p):
        m = ShapeHeatPump(hp, carnot(*p))
        return [SSC.of(m, ScopApplication.W35) / w35 - 1, SSC.of(m, ScopApplication.W55) / w55 - 1]

    fit = least_squares(residual, x0=x0, bounds=([0.1, -20.0], [1.0, 60.0]))
    return fit.x, float(np.max(np.abs(fit.fun)))


def evaluate(args):
    v, params = args
    g = v["group"]
    hp = heatpump(g)
    w35, w55 = v["scop"]
    cert = {label: v["points"][label]["cert"] for label, *_ in POINTS if label in v["points"]}
    res = {"hplib_cal": {l: v["points"][l]["mean"] / cert[l] - 1 for l in cert if "mean" in v["points"][l]}}
    shapes = {"carnot": carnot(*params["carnot"][g]), "carnot0": carnot(params["carnot0"][g][0], 0.0)}
    shapes.update({k: s[g] for k, s in SHAPES_FIXED.items()})
    if g == 1:
        shapes["carnotdf"] = carnot_defrost(*params["carnotdf"])
    machines = {}
    for name, shape in shapes.items():
        m = ShapeHeatPump(hp, shape)
        machines[name + "_raw"] = (m, None)
        try:
            machines[name + "_cal"] = (m, ScopCalibration.of(m, w35, w55))
        except ValueError:
            pass
    try:
        (eta, d), miss = solve_scop(hp, w35, w55, params["carnot"][g])
        if miss < 0.01:
            machines["carnot_scop"] = (ShapeHeatPump(hp, carnot(eta, d)), None)
            res["carnot_scop_params"] = (eta, d)
    except Exception:  # noqa
        pass
    for name, (m, cal) in machines.items():
        res[name] = {l: cop_at(m, cal, g, o, t) / cert[l] - 1 for l, o, t, _w in POINTS if l in cert}
    # cycling factor applied to the part-load points
    cyc = {}
    for l in cert:
        if l.endswith("pl"):
            f, cr = cycling_factor(v["record"], l)
            cyc[l] = (f, cr)
    res["cyc"] = cyc
    # hot water: EN 16147 COP_DHW where given, model at A7 averaged over outlet 25..T_ref+5
    dhw = v["record"]["dhw"]
    if dhw.get("cop_dhw") and dhw.get("t_ref"):
        outs = np.linspace(25, dhw["t_ref"] + 5, 8)
        res["dhw"] = {"cert": dhw["cop_dhw"], "t_ref": dhw["t_ref"]}
        for name in ("hplib_cal_proxy", "carnot_cal", "carnot_scop", "w2h_cal"):
            key = name if name != "hplib_cal_proxy" else None
            if key is None:
                cal = ScopCalibration.of(hp, w35, w55)
                vals = [cop_at(hp, cal, g, 7, o) for o in outs]
            elif key in machines:
                m, cal = machines[key]
                vals = [cop_at(m, cal, g, 7, o) for o in outs]
            else:
                continue
            res["dhw"][name] = 1.0 / np.mean([1.0 / x for x in vals])
    # capacity: full-load capacity at Tbiv (W55 line) over EN 14511 A7/W55, certified vs hplib Generic
    sec = v["record"]["W55"]
    tb, pt55 = sec.get("tbiv"), v["record"]["en14511"].get("pth_W55")
    if g == 1 and tb is not None and pt55 and sec.get("prated") and -10 <= tb <= 2:
        demand = sec["prated"] * (tb - 16) / (-26)
        outlet = SSC.flow_temperature(ScopApplication.W55, tb)
        hp_ratio = float(hp.simulate(t_in_primary=tb, t_in_secondary=outlet - 5, t_amb=tb, mode=1)["P_th"]) / float(
            hp.simulate(t_in_primary=7, t_in_secondary=50, t_amb=7, mode=1)["P_th"])
        res["cap"] = {"cert": demand / pt55, "hplib": hp_ratio, "tbiv": tb}
    return res


def main():
    data = json.load(open(sys.argv[1]))
    cdh = read_cdh(sys.argv[2])
    units = []
    for v in data.values():
        if "error" in v or v.get("group") not in (1, 2) or not (2.0 < v["scop"][1] < v["scop"][0] < 8.0):
            continue
        v["record"]["cdh"] = cdh.get((v["record"]["file"], v["record"]["model"]), {})
        units.append(v)
    params = {"carnot": {}, "carnot0": {}}
    for g in (1, 2):
        us = [v for v in units if v["group"] == g]
        params["carnot"][g] = list(fit_pooled(us, lambda e, d: carnot(e, d), (0.45, 5.0)))
        params["carnot0"][g] = list(fit_pooled(us, lambda e: carnot(e, 0.0), (0.45,)))
    air = [v for v in units if v["group"] == 1]
    params["carnotdf"] = list(fit_pooled(air, carnot_defrost, (0.45, 5.0, 0.2, 2.0, 4.0)))
    print("params", json.dumps(params))
    if len(sys.argv) > 4:
        units = units[::int(sys.argv[4])]
    with Pool(6) as pool:
        results = pool.map(evaluate, [(v, params) for v in units], chunksize=8)
    json.dump({"params": params, "units": [{"group": v["group"], "scop": v["scop"], "model": v["record"]["model"],
                                            "manufacturer": v["record"]["Manufacturer"], **r}
                                           for v, r in zip(units, results)]},
              open(sys.argv[3], "w"))


if __name__ == "__main__":
    main()

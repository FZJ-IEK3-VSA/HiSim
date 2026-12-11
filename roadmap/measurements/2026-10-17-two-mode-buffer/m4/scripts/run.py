"""Measuring runner for the buffer-model comparison (2026-10-17).

Usage: run.py <variant M|S> <energy-system yaml> <simulation yaml> <workdir>
Prints one JSON line (and writes it to <workdir>/result.json).

Builds the file with the declarative executor inside a CalculationScope (as the baseline runner of
WORK_DIR/baseline-runs/scripts/run.py did), wraps Simulator.process_one_timestep to record
the passes and the force_convergence flag per step, and reads the space-heating chain's energies, the buffer's
balance and the turnover a = (m_gen + m_hds) dt / M_buffer from the result frame.
"""
import datetime
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np

variant, source, params, work = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])

import hisim  # noqa: E402
from hisim.calculation_scope import CalculationScope  # noqa: E402
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system  # noqa: E402

import os  # noqa: E402
if os.environ.get("PATCH_WINDOW"):
    # Scratch monkeypatch (not a repository change): stage D's window margin (commit 351e4854 on the S stack),
    # the occupants open the windows only more than 0.01 K above the cooling set temperature.
    import inspect, textwrap
    from hisim.components.building import building as building_module
    src = textwrap.dedent(inspect.getsource(building_module.Building.i_simulate))
    import re
    pattern = r"\n(\s*)< indoor_air_temperature_in_celsius\n(\s*)and temperature_outside_in_celsius"
    assert len(re.findall(pattern, src)) == 1, "window anchor not found"
    src = re.sub(pattern, r"\n\1< indoor_air_temperature_in_celsius - 0.01\n\2and temperature_outside_in_celsius", src)
    ns = {}
    exec(compile(src, building_module.__file__, "exec"), building_module.__dict__, ns)
    building_module.Building.i_simulate = ns["i_simulate"]
    PATCHED = "window_margin_0.01K"
else:
    PATCHED = None
work.mkdir(parents=True, exist_ok=True)
twin = source.name.replace(".energy_system.yaml", "")[2:]  # strip "M_" / "S_"
es = work / f"{twin}.energy_system.yaml"
shutil.copy(source, es)
rd = work / "results"
passes, forced = [], []
lines = []
state = {"step": None}
loop_times = []
t0 = time.perf_counter()
out = {"variant": variant, "patch": PATCHED, "twin": twin, "hisim_path": str(Path(hisim.__file__).resolve().parent)}
with CalculationScope.open(label=str(es), run_directory=str(rd)):
    sp = SimulationParametersReader.read(params)
    sp.result_directory = str(rd)
    dt = sp.seconds_per_timestep
    out["dt"] = dt
    out["part_load_above_seconds"] = getattr(sp, "part_load_above_seconds", None)
    sim = build_energy_system(es, sp).simulator
    orig = sim.process_one_timestep

    def counting(step, stsv):
        state["step"] = step
        if step == 0:
            loop_times.append(time.perf_counter())
        r = orig(step, stsv)
        lines.append(r[0].values)
        passes.append(r[1])
        forced.append(bool(r[2]))
        if len(loop_times) == 1:
            loop_times.append(0.0)
        loop_times[1] = time.perf_counter()
        return r

    sim.process_one_timestep = counting
    comps = {type(w.my_component).__name__: w.my_component for w in sim.wrapped_components}
    # M2 instrumentation: prove both fixes are loaded and count the energy manager's forced passes.
    import inspect as _inspect
    from hisim.components.building import building as _bmod
    from hisim.components import controller_l2_energy_management_system as _ems_mod
    out["window_margin_k"] = getattr(_bmod.Building, "WINDOW_OPENING_MARGIN_IN_KELVIN", None)
    out["ems_file"] = _ems_mod.__file__
    out["ems_holds_raise"] = "if not force_convergence:" in _inspect.getsource(_ems_mod)
    _ems_counts = {"calls": 0, "forced_calls": 0}
    for _w in sim.wrapped_components:
        if type(_w.my_component).__name__.startswith("L2GenericEnergyManagementSystem"):
            _ems = _w.my_component
            _orig_ems = _ems.i_simulate

            def _ems_sim(timestep, stsv, force_convergence, _o=_orig_ems):
                _ems_counts["calls"] += 1
                _ems_counts["forced_calls"] += int(bool(force_convergence))
                return _o(timestep, stsv, force_convergence)

            _ems.i_simulate = _ems_sim
            out["ems_class"] = type(_ems).__name__
    _win = {"open_true": 0}
    _orig_win = _bmod.Building.occupants_open_the_windows.__func__ if hasattr(_bmod.Building, "occupants_open_the_windows") else None
    if _orig_win is not None:
        def _win_wrap(cls, *a, **k):
            r = _orig_win(cls, *a, **k)
            _win["open_true"] += int(bool(r))
            return r
        _bmod.Building.occupants_open_the_windows = classmethod(_win_wrap)
    trace_from = os.environ.get("TRACE_FROM_STEP")
    if trace_from is not None:
        exec(open(Path(__file__).parent / "trace_patch.py").read(), {"sim": sim, "trace_from": int(trace_from), "work": work, "state": state})
    building = comps["Building"]
    set_heating = building.set_heating_temperature_in_celsius
    buf = comps["SimpleHotWaterStorage"]
    hds = comps["HeatDistribution"]
    out["buffer_water_mass_kg"] = float(buf.water_mass_in_storage_in_kg)
    out["hds_design_flow_kg_s"] = float(hds.heating_distribution_system_water_mass_flow_rate_in_kg_per_second)
    hp = comps.get("MoreAdvancedHeatPumpHPLib")
    if hp is not None:
        out["hp_set_thermal_output_power_w"] = float(hp.config.set_thermal_output_power_in_watt)
    try:
        sim.run_all_timesteps()
        status = "ok"
    except Exception as error:  # noqa: BLE001  record every abort
        step = state["step"]
        when = sp.start_date + datetime.timedelta(seconds=dt * step) if step is not None else None
        status = "abort"
        out["abort_step"] = step
        out["abort_time"] = str(when)
        out["abort_message"] = (type(error).__name__ + ": " + str(error))[:40000]
    t_end = time.perf_counter()
    if status == "ok":
        frame = sim.results_data_frame
    else:
        # partial frame up to the last converged step, to compare the window before the abort
        import pandas as pd
        names = [o.get_pretty_name() for o in sim.all_outputs]
        frame = pd.DataFrame(data=lines, columns=names)
        frame.index = pd.date_range(start=sp.start_date, periods=len(lines), freq=f"{dt}s")
        out["partial_until"] = str(frame.index[-1]) if len(lines) else None
del lines

out.update({"status": status, "steps": len(passes), "wall_s": round(t_end - t0, 1)})
for _k in ("Building", "HeatDistribution"):
    if hasattr(comps.get(_k), "m3_counts"):
        out[f"m3_{_k}"] = comps[_k].m3_counts
out["ems_calls"] = _ems_counts["calls"]; out["ems_forced_calls"] = _ems_counts["forced_calls"]; out["window_open_decisions"] = _win["open_true"]
if len(loop_times) == 2:
    out["loop_s"] = round(loop_times[1] - loop_times[0], 1)
pa = np.array(passes)
fa = np.array(forced)
if len(pa):
    out["mean_passes"] = round(float(pa.mean()), 3)
    out["max_passes"] = int(pa.max())
    out["p99_passes"] = float(np.percentile(pa, 99))
    out["forced_steps"] = int(fa.sum())
    out["steps_ge_50_passes"] = int((pa >= 50).sum())
    out["steps_gt_100_passes"] = int((pa > 100).sum())
    out["steps_ge_10_passes"] = int((pa >= 10).sum())
    out["total_passes"] = int(pa.sum())
np.save(work / "passes.npy", pa)
np.save(work / "forced.npy", fa)
if frame is not None and len(frame):
    (work / "columns.txt").write_text("\n".join(frame.columns))
    hk = dt / 3600.0 / 1000.0  # W -> kWh per step

    def find(fragment, prefix=None):
        names = [n for n in frame.columns if (" - " + fragment + " [") in n and (prefix is None or n.startswith(prefix + " - "))]
        if len(names) != 1:
            return None
        return frame[names[0]].to_numpy(dtype=float)

    # generator space heating and its flow
    gen_flow = None
    boiler_names = sorted({n.split(" - ")[0] for n in frame.columns if " - ThermalOutputPowerSh [" in n})
    if boiler_names:
        g = boiler_names[0]
        out["generator"] = g
        booked = find("ThermalOutputPowerSh", g)
        out["sh_fuel_kwh"] = round(float(find("EnergyDemandSh", g).sum()) / 1000.0, 1)
        out["dhw_fuel_kwh"] = round(float(find("EnergyDemandDhw", g).sum()) / 1000.0, 1)
        out["dhw_booked_kwh"] = round(float(find("ThermalOutputPowerDhw", g).sum()) * hk, 1)
        gen_flow = find("WaterOutputMassFlowSh", g)
    else:
        out["generator"] = "MoreAdvancedHeatPumpHPLib"
        booked = find("ThermalOutputPowerSH")
        out["sh_fuel_kwh"] = round(float(find("ElectricalInputPowerSH").sum()) * hk, 1)
        out["dhw_fuel_kwh"] = round(float(find("ElectricalInputPowerDHW").sum()) * hk, 1)
        out["dhw_booked_kwh"] = round(float(find("ThermalOutputPowerDHW").sum()) * hk, 1)
        gen_flow = find("MassFlowOutputSH")
    out["sh_booked_kwh"] = round(float(booked.sum()) * hk, 2)
    b = "SimpleHotWaterStorage"
    buf_gen = find("ThermalPowerFromHeatGenerator", b)
    buf_sec = find("ThermalPowerFromSecondaryHeatGenerator", b)
    if buf_sec is None:
        buf_sec = np.zeros_like(buf_gen)
    buf_hds = find("ThermalPowerConsumptionHeatDistribution", b)
    loss = find("StandbyHeatLoss", b)
    du_wh = find("ThermalEnergyIncreaseInStorage", b)
    content = find("ThermalEnergyInStorage", b)
    delivered = find("ThermalPowerDelivered", "HeatDistributionSystem")
    hds_flow = find("WaterMassFlowHDS", "HeatDistributionSystem")
    out["sh_delivered_kwh"] = round(float(delivered.sum()) * hk, 2)
    out["buffer_from_generator_kwh"] = round(float((buf_gen + buf_sec).sum()) * hk, 2)
    out["buffer_to_hds_kwh"] = round(float(buf_hds.sum()) * hk, 2)
    out["buffer_loss_kwh"] = round(float(loss.sum()) * hk, 2)
    out["buffer_dU_kwh"] = round(float(du_wh.sum()) / 1000.0, 3)
    out["buffer_content_change_kwh"] = round(float(content[-1] - content[0]) / 1000.0, 3)
    residual_wh = (buf_gen + buf_sec - buf_hds - loss) * dt / 3600.0 - du_wh
    out["buffer_residual_year_kwh"] = float(residual_wh.sum() / 1000.0)
    out["buffer_residual_max_step_wh"] = float(np.max(np.abs(residual_wh)))
    out["booked_minus_buffer_in_kwh"] = round(float((booked - buf_gen).sum()) * hk, 3)
    out["delivered_minus_buffer_out_kwh"] = round(float((delivered - buf_hds).sum()) * hk, 3)
    # turnover
    M = out["buffer_water_mass_kg"]
    a = (gen_flow + hds_flow) * dt / M
    firing = gen_flow > 1e-9
    out["firing_steps"] = int(firing.sum())
    if firing.any():
        out["a_median_firing"] = round(float(np.median(a[firing])), 4)
        out["a_p90_firing"] = round(float(np.percentile(a[firing], 90)), 4)
        out["gen_flow_median_firing_kg_s"] = round(float(np.median(gen_flow[firing])), 4)
        out["hds_flow_median_firing_kg_s"] = round(float(np.median(hds_flow[firing])), 4)
        out["mean_passes_firing"] = round(float(pa[firing].mean()), 3)
        out["forced_firing"] = int(fa[firing].sum())
        th = 1 - (-np.expm1(-a[firing])) / a[firing]
        out["theta_median_firing"] = round(float(np.median(th)), 4)
    out["a_max_flows"] = round(float((gen_flow.max() + hds_flow.max()) * dt / M), 4)
    out["gen_flow_max_kg_s"] = round(float(gen_flow.max()), 4)
    out["hds_flow_max_kg_s"] = round(float(hds_flow.max()), 4)
    plr = [n for n in frame.columns if "PartLoad" in n]
    out["part_load_columns"] = plr
    for n in plr:
        v = frame[n].to_numpy(dtype=float)
        short = n.split(" [")[0]
        out[f"mean_ratio_firing::{short}"] = round(float(v[firing].mean()), 4) if firing.any() else None
        out[f"share_below_1::{short}"] = round(float(((v > 0) & (v < 0.999)).mean()), 4)
    tap = find("ThermalPowerConsumptionDHW", "DHWStorage")
    out["dhw_drawn_kwh"] = round(float(tap.sum()) * hk, 1)
    out["dhw_unmet_kwh"] = round(float(find("ThermalEnergyUnmetDHWInWattHour", "DHWStorage").sum()) / 1000.0, 3)
    indoor = find("TemperatureIndoorAir", "Building")
    out["degree_hours_frame"] = round(float(np.clip(set_heating - 1.0 - indoor, 0, None).sum()) * dt / 3600.0, 1)
    out["min_indoor"] = round(float(indoor.min()), 2)
    temp = find("WaterMeanTemperatureInStorage", b)
    out["buffer_min_T"] = round(float(temp.min()), 2)
    out["buffer_max_T"] = round(float(temp.max()), 2)
    out["buffer_mean_T"] = round(float(temp.mean()), 3)
    out["sh_cop_seasonal"] = round(out["sh_booked_kwh"] / out["sh_fuel_kwh"], 4) if out["sh_fuel_kwh"] else None
    try:
        out["pass_limit"] = int(type(sim).maximum_passes_for_step_length(int(dt)))
    except Exception:
        pass
    keep = [c for c in frame.columns if any(k in c for k in (
        "TemperatureIndoorAir", "WaterMeanTemperatureInStorage", "ThermalPowerDelivered", "ThermalOutputPower",
        "ElectricalInputPower", "EnergyDemand", "ThermalPowerFromHeatGenerator", "ThermalPowerConsumptionHeatDistribution",
        "StandbyHeatLoss", "ThermalEnergyInStorage", "MassFlow", "PartLoad", "TargetTemperatureSh", "AtEndOfStep",
        "OperatingMode", "ControlSignalToGenericBoiler", "State_SH", "SpaceHeatingSupplyTemperatureSet", "HeatingSeason",
        "WaterTemperatureToHeatGenerator"))]
    if dt >= 900:
        frame[keep].astype("float32").to_csv(work / "key_columns.csv.gz")
    else:
        frame[keep].groupby(np.arange(len(frame)) // int(3600 / dt)).mean().astype("float32").to_csv(
            work / "key_columns_hourly.csv.gz")
kpi_file = rd / "all_kpis.json"
if kpi_file.exists():
    leaves = {}

    def walk(x, p=""):
        if isinstance(x, dict):
            if "value" in x and "unit" in x:
                leaves[p] = x["value"]
                return
            for k, v in x.items():
                walk(v, p + "/" + k)

    walk(json.loads(kpi_file.read_text()))
    for key, label in (("Degree-hours of building indoor air temperature more than 1.0 K below", "kpi_degree_hours"),
                       ("Unmet DHW heat demand", "kpi_dhw_unmet_kwh"),
                       ("Thermal output energy of heat distribution system", "kpi_hds_output_kwh")):
        hits = [v for k, v in leaves.items() if key in k]
        if len(hits) == 1:
            out[label] = round(float(hits[0]), 2) if hits[0] is not None else None
    (work / "kpi_leaves.json").write_text(json.dumps(leaves, indent=1))
line = json.dumps(out)
(work / "result.json").write_text(line + "\n")
print(line, flush=True)

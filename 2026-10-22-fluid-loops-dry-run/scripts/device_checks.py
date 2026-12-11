"""Dry run of the per-device energy check of the hydraulic-circuits spec, on the recorded runs of a January week.

For every water circuit of a run (the circuit table of the audit's books.py) and for each of its two devices, the
heat the device books (its ThermalPower output) is compared per step with the heat the circuit's three published
columns carry, m c (T_sup - T_ret) in W, where m is the circuit's one flow column, T_sup the supply the sender
publishes and the receiver reads, and T_ret the return the receiver publishes and the sender reads. Both devices see
the same three columns, so the derived heat is the same for both; what differs is what each books. A step fails
when |booked - derived| * dt exceeds max(1e-6 kWh, 0.1 % of the step's derived heat), the energy balance check's
own per-step tolerance.

Usage: device_checks.py <run_dir> [...]
"""
import json
import re
import sys

import numpy as np
import pandas as pd

C = 4180.0
GEN = r"(CondensingGasBoiler|ConventionalOilBoiler|ConventionalPelletBoiler|ConventionalWoodChipBoiler|CondensingHydrogenBoiler|boiler)"
# (label, pump owner, sender power, receiver power, flow, supply T, return T)
CIRCUITS = [
    ("boiler SH -> buffer", "boiler", GEN + " - ThermalOutputPowerSh", "SimpleHotWaterStorage - ThermalPowerFromHeatGenerator",
     GEN + " - WaterOutputMassFlowSh", GEN + " - WaterOutputTemperatureSh", "SimpleHotWaterStorage - WaterTemperatureToHeatGenerator"),
    ("boiler SH -> HDS (no buffer)", "hds", GEN + " - ThermalOutputPowerSh", "hds - ThermalPowerDelivered",
     "hds - WaterMassFlowHDS", GEN + " - WaterOutputTemperatureSh", "hds - WaterTemperatureOutput"),
    ("HP SH -> buffer", "heat pump", "MoreAdvancedHeatPumpHPLib - ThermalOutputPowerSH", "SimpleHotWaterStorage - ThermalPowerFromHeatGenerator",
     "MoreAdvancedHeatPumpHPLib - MassFlowOutputSH", "MoreAdvancedHeatPumpHPLib - TemperatureOutputSH", "SimpleHotWaterStorage - WaterTemperatureToHeatGenerator"),
    ("buffer -> HDS", "HDS", "SimpleHotWaterStorage - ThermalPowerConsumptionHeatDistribution", "HeatDistributionSystem - ThermalPowerDelivered",
     "HeatDistributionSystem - WaterMassFlowHDS", "SimpleHotWaterStorage - WaterTemperatureToHeatDistribution", "HeatDistributionSystem - WaterTemperatureOutput"),
    ("DH SH -> HDS (no buffer)", "HDS", "DistrictHeating - ThermalOutputShPower", "HeatDistributionSystem - ThermalPowerDelivered",
     "HeatDistributionSystem - WaterMassFlowHDS", "DistrictHeating - WaterOutputShTemperature", "HeatDistributionSystem - WaterTemperatureOutput"),
    ("boiler DHW -> tank", "boiler", GEN + " - ThermalOutputPowerDhw", "DHWStorage - ThermalPowerFrom(Secondary)?HeatGenerator",
     GEN + " - WaterOutputMassFlowDhw", GEN + " - WaterOutputTemperatureDhw", "DHWStorage - StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
    ("HP DHW -> tank", "heat pump", "MoreAdvancedHeatPumpHPLib - ThermalOutputPowerDHW", "DHWStorage - ThermalPowerFrom(Secondary)?HeatGenerator",
     "MoreAdvancedHeatPumpHPLib - MassFlowOutputDHW", "MoreAdvancedHeatPumpHPLib - TemperatureOutputDHW", "DHWStorage - StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
    ("DH DHW -> tank", "substation", "DistrictHeating - ThermalOutputDhwPower", "DHWStorage - ThermalPowerFromHeatGenerator",
     "DistrictHeating - WaterOutputDhwMassFlowRate", "DistrictHeating - WaterOutputDhwTemperature", "DHWStorage - StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
    ("electric DHW -> tank", "heater", "ElectricHeating - ThermalOutputDhwPower", "DHWStorage - ThermalPowerFromHeatGenerator",
     "ElectricHeating - WaterOutputDhwMassFlowRate", "ElectricHeating - WaterOutputDhwTemperature", "DHWStorage - StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
    ("solar -> tank", "solar pump", "SolarThermalSystem - ThermalPowerOutput", "DHWStorage - ThermalPowerFromHeatGenerator",
     "SolarThermalSystem - WaterMassFlowOutput", "SolarThermalSystem - WaterTemperatureOutput", "DHWStorage - StepMeanWaterTemperatureToHeatGeneratorInCelsius"),
]


def find(frame, pattern):
    pattern = pattern.replace("DistrictHeating - ", "(DistrictHeating|heating-Generator) - ").replace(
        "DHWStorage - ", "(DHWStorage|dhw-DHWStorage) - "
    )
    rx = re.compile("^" + pattern + r" \[")
    return [c for c in frame.columns if rx.match(c)]


def check(booked_w, derived_w, dt, index):
    """One device's per-step energy check: failing steps, first failure, largest and summed difference."""
    diff_w = booked_w - derived_w
    tol_w = np.maximum(1e-6 * 3.6e6 / dt, 1e-3 * np.abs(derived_w))
    failing = np.abs(diff_w) > tol_w
    first = int(np.argmax(failing)) if failing.any() else None
    out = {
        "failing_steps": int(failing.sum()),
        "max_abs_diff_w": round(float(np.abs(diff_w).max()), 1),
        "sum_abs_diff_kwh": round(float(np.abs(diff_w).sum() * dt / 3.6e6), 3),
        "net_diff_kwh": round(float(diff_w.sum() * dt / 3.6e6), 3),
    }
    if first is not None:
        out["first_failing_step"] = first
        out["first_failing_time"] = str(index[first])
        out["first_booked_w"] = round(float(booked_w[first]), 1)
        out["first_derived_w"] = round(float(derived_w[first]), 1)
    return out


def analyse(run):
    info = json.load(open(run + "/info.json"))
    dt = info["dt"]
    kwh = dt / 3.6e6
    frame = pd.read_pickle(run + "/results.pkl")
    out = {"run": run.split("/")[-1], "forced": info["forced_steps"], "circuits": []}
    for label, owner, snd, rcv, m, ts, tr in CIRCUITS:
        cs, cm, cts, ctr = find(frame, snd), find(frame, m), find(frame, ts), find(frame, tr)
        if not (cs and cm and cts and ctr):
            continue
        rhits = find(frame, rcv)
        if not rhits:
            continue
        if len(rhits) > 1:
            rhits = sorted(rhits, key=lambda c: np.abs(frame[c].to_numpy(float) - frame[cs[0]].to_numpy(float)).sum())
        sender = frame[cs[0]].to_numpy(float)
        receiver = frame[rhits[0]].to_numpy(float)
        flow = frame[cm[0]].to_numpy(float)
        derived = flow * C * (frame[cts[0]].to_numpy(float) - frame[ctr[0]].to_numpy(float))
        out["circuits"].append({
            "circuit": label, "pump_owner": owner,
            "sender": cs[0].split(" [")[0], "receiver": rhits[0].split(" [")[0],
            "sender_kwh": round(sender.sum() * kwh, 2), "receiver_kwh": round(receiver.sum() * kwh, 2),
            "derived_kwh": round(derived.sum() * kwh, 2),
            "max_flow_kg_per_s": round(float(flow.max()), 3),
            "sender_check": check(sender, derived, dt, frame.index),
            "receiver_check": check(receiver, derived, dt, frame.index),
        })
    return out


for run in sys.argv[1:]:
    print(json.dumps(analyse(run.rstrip("/"))))

"""Expand variants of the gas composed file to see what the assembly layer accepts."""
import copy, sys, traceback
from pathlib import Path
import yaml
from hisim.energy_system.loader import load_energy_system, dump_energy_system
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.groups import expand_groups
from hisim.energy_system.loader import run_load_rules
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.configure import configure_energy_system

base = yaml.safe_load(Path("energy_systems/household_gas_building_sizer.composed.energy_system.yaml").read_text())

def attempt(label, mutate):
    doc = copy.deepcopy(base)
    mutate(doc)
    try:
        model = load_energy_system(yaml.safe_dump(doc, sort_keys=False))
        flat, record = expand_imports(model)
        expanded, _ = expand_groups(flat)
        run_load_rules(expanded, {}, None)
        bindings = validate_classes(expanded)
        configured = configure_energy_system(expanded, bindings=bindings)
        names = [b.name for b in bindings]
        print(f"OK   {label}: {len(names)} components: {names}")
        return expanded
    except Exception as error:
        print(f"FAIL {label}: {type(error).__name__}: {str(error)[:700]}")

attempt("as committed", lambda d: None)
def two(d):
    d["imports"]["pv"]["instances"] = {"south": {"power_in_watt": 4000.0}, "east": {"power_in_watt": 3000.0, "azimuth_in_degree": 90.0}}
attempt("two pv instances", two)
def nopv(d):
    del d["imports"]["pv"]
attempt("no pv import (battery kept)", nopv)
def nobatt(d):
    del d["imports"]["battery"]; del d["imports"]["control"]
    d["components"]["Building"]["optional-bind"] = {}
    d["components"]["HeatingCurveController"]["optional-bind"] = {}
    for k in ("Building", "HeatingCurveController"):
        if not d["components"][k]["optional-bind"]: del d["components"][k]["optional-bind"]
attempt("no battery, no control (metered_directly)", nobatt)
def zeropv(d):
    d["imports"]["pv"]["instances"] = {"pv_system": {"power_in_watt": 0.0}}
attempt("pv power 0", zeropv)
def bigpv(d):
    d["imports"]["pv"]["instances"] = {"pv_system": {"power_in_watt": 45000.0}}
attempt("pv power 45 kW", bigpv)
def bigboiler(d):
    d["imports"]["heating"]["parameters"] = {"power_in_watt": 60000.0}
attempt("boiler 60 kW", bigboiler)
def smallbatt(d):
    d["imports"]["battery"]["instances"] = {"battery": {"capacity_in_kwh": 0.5, "power_in_watt": 250.0}}
attempt("battery 0.5 kWh", smallbatt)
def share0(d):
    d["imports"]["pv"]["instances"] = {"pv_system": {"share_of_maximum_pv_potential": 0.0}}
    d["imports"]["battery"]["instances"] = {"battery": {"capacity_in_kwh": 5.0, "power_in_watt": 2500.0}}
expanded = attempt("pv share 0 beside a stated battery", share0)
from hisim.renovisor.economics import RealizedTwin
for name, cls, config in RealizedTwin.of(expanded).components:
    if cls in ("PVSystem", "Battery"):
        print("  ", name, {k: getattr(config, k) for k in ("power_in_watt", "share_of_maximum_pv_potential", "custom_battery_capacity_generic_in_kilowatt_hour", "custom_pv_inverter_power_generic_in_watt") if hasattr(config, k)})

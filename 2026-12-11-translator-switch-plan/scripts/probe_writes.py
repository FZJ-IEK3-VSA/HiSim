"""For every capability probe: translate, collect every edit, map it onto assemblies, count gaps and range misses."""
import collections, json, sys, time
from pathlib import Path
import yaml
sys.path.insert(0, ".")
from hisim.renovisor.capabilities import ProbeSet, ProbeRunner
from hisim.renovisor.request import RequestError

LIB = Path("energy_systems/assemblies")
def params(name):
    d = yaml.safe_load((LIB / f"{name}.assembly.yaml").read_text())
    return d.get("parameters") or {}
HEATING_BY_BASE = {
    "household_gas_building_sizer": "heating/gas_condensing_boiler",
    "household_oil_building_sizer": "heating/oil_boiler",
    "household_pellets_building_sizer": "heating/pellet_boiler",
    "household_wood_chips_building_sizer": "heating/wood_chip_boiler",
    "household_hydrogen_boiler_building_sizer": "heating/hydrogen_boiler",
    "household_heatpump_building_sizer": "heating/air_source_heat_pump",
    "household_electric_heating_building_sizer": "heating/electric_resistive",
    "household_district_heating_building_sizer": "heating/district_heating",
}
GENERATORS = {"CondensingGasBoiler","ConventionalOilBoiler","ConventionalPelletBoiler","ConventionalWoodChipBoiler",
              "CondensingHydrogenBoiler","MoreAdvancedHeatPumpHPLib","ElectricHeating","DistrictHeating"}
# (component role, field) -> (assembly or None for heating, parameter)
FIELD_TO_PARAM = {
    ("GEN", "maximal_thermal_power_in_watt"): "power_in_watt",
    ("GEN", "connected_load_in_w"): "power_in_watt",
    ("GEN", "maximum_electric_power_w"): "power_in_watt",
    ("GEN", "set_thermal_output_power_in_watt"): "thermal_power_in_watt",
    ("GEN", "standardized_scop_en14825_w35"): "scop_en14825_w35",
    ("GEN", "standardized_scop_en14825_w55"): "scop_en14825_w55",
    ("SimpleHotWaterStorage", "volume_heating_water_storage_in_liter"): "buffer_volume_in_liter",
    ("DHWStorage", "volume_heating_water_storage_in_liter"): ("dhw/indirect_cylinder", "volume_in_liter"),
    ("PVSystem", "azimuth"): ("pv/array", "azimuth_in_degree"),
    ("PVSystem", "tilt"): ("pv/array", "tilt_in_degree"),
    ("PVSystem", "power_in_watt"): ("pv/array", "power_in_watt"),
    ("PVSystem", "share_of_maximum_pv_potential"): ("pv/array", "share_of_maximum_pv_potential"),
    ("Battery", "custom_battery_capacity_generic_in_kilowatt_hour"): ("storage/battery", "capacity_in_kwh"),
    ("Battery", "custom_pv_inverter_power_generic_in_watt"): ("storage/battery", "power_in_watt"),
    ("SolarThermalSystem", "area_m2"): ("heating/solar_thermal", "area_in_m2"),
}
SITE = {"Building", "Weather", "UTSPConnector", "HeatDistributionController"}
stats = collections.Counter()
gaps = collections.Counter(); out_of_range = collections.Counter(); examples = {}
bases = collections.Counter(); kinds = collections.Counter(); per_target = collections.Counter()
runner = ProbeRunner(Path("energy_systems"))
anchor = ProbeSet.anchor()
probes = ProbeSet.build()
t0 = time.perf_counter()
for probe in probes:
    try:
        tr = runner.translate(probe.document(anchor))
    except RequestError:
        stats["refused"] += 1; continue
    except Exception as e:
        stats["error"] += 1; continue
    stats["translated"] += 1
    stem = tr.base_file_name.split(".")[0]
    bases[stem] += 1
    for edit in tr.edits:
        kinds[edit.kind.value] += 1
        if edit.kind.value != "CONFIG_VALUE":
            continue
        loc = edit.location  # components.X.config.field
        parts = loc.split(".")
        comp, field = parts[1], parts[-1]
        per_target[f"{comp}.{field}"] += 1
        if comp in SITE:
            stats["site writes"] += 1; continue
        role = "GEN" if comp in GENERATORS else comp
        key = (role, field)
        target = FIELD_TO_PARAM.get(key)
        if target is None:
            gaps[f"{comp}.{field}"] += 1; examples.setdefault(f"{comp}.{field}", (probe.name, edit.value)); continue
        if isinstance(target, str):
            heating = HEATING_BY_BASE.get(stem)
            if heating is None:
                gaps[f"{comp}.{field} (base {stem})"] += 1; continue
            assembly, param = heating, target
        else:
            assembly, param = target
        decl = params(assembly).get(param)
        if decl is None:
            gaps[f"{assembly}.{param} (from {comp}.{field})"] += 1; examples.setdefault(f"{assembly}.{param} (from {comp}.{field})", (probe.name, edit.value)); continue
        rng = decl.get("range")
        v = edit.value
        if rng and isinstance(v, (int, float)) and not (rng["min"] <= v <= rng["max"]):
            k = f"{assembly}.{param} range [{rng['min']}, {rng['max']}]"
            out_of_range[k] += 1
            examples.setdefault(k, set()).add(v) if isinstance(examples.get(k, set()), set) else None
print(f"{len(probes)} probes in {time.perf_counter()-t0:.0f} s", dict(stats))
print("bases:", dict(bases)); print("edit kinds:", dict(kinds))
print("\nconfig writes by target (count over all probes):")
for k, n in sorted(per_target.items()): print(f"  {n:5d} {k}")
print("\nno assembly parameter:")
for k, n in gaps.most_common(): print(f"  {n:5d} {k}  e.g. {examples.get(k)}")
print("\noutside the assembly range:")
for k, n in out_of_range.most_common(): print(f"  {n:5d} {k}  values {sorted(examples.get(k, []))[:12]}")

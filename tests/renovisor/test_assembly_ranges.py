"""Every request bound feeding an assembly parameter lies inside that parameter's range (assemblies_spec.md D35).

A range is both the harness's test box (D24) and an import check (EF-76), so a request value that the
translator writes into an assembly parameter has to be admitted by the parameter's range. Until the
translator's role map (hisim-translator-role-writer-a142) exists, the table here names each request
bound and the assembly parameters it feeds by hand.
"""

from pathlib import Path
from typing import Dict, List, Tuple

import pytest

from hisim.components.advanced_battery_bslib import BatteryConfig
from hisim.components.simple_water_storage import HotWaterStorageSizingEnum, SimpleHotWaterStorageConfig
from hisim.config import SizingContext, concrete
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.loadtypes import InstallationLocation
from hisim.renovisor.constants import BatteryLaw
from hisim.renovisor.emitters import DesignDay
from hisim.renovisor.request import Bounds

#: The request bound (measure item) and every (assembly path, parameter) it feeds.
PAIRS: Dict[str, List[Tuple[str, str]]] = {
    "heating_system.power_in_watt": [
        ("heating/gas_condensing_boiler", "power_in_watt"),
        ("heating/gas_conventional_boiler", "power_in_watt"),
        ("heating/oil_boiler", "power_in_watt"),
        ("heating/oil_condensing_boiler", "power_in_watt"),
        ("heating/pellet_boiler", "power_in_watt"),
        ("heating/wood_chip_boiler", "power_in_watt"),
        ("heating/hydrogen_boiler", "power_in_watt"),
        ("heating/district_heating", "power_in_watt"),
        ("heating/electric_resistive", "power_in_watt"),
    ],
    "heating_system.power_w35_in_watt": [
        ("heating/air_source_heat_pump", "thermal_power_in_watt"),
        ("heating/air_source_heat_pump_space_heating_only", "thermal_power_in_watt"),
    ],
    "heating_system.power_w55_in_watt": [
        ("heating/air_source_heat_pump", "thermal_power_in_watt"),
        ("heating/air_source_heat_pump_space_heating_only", "thermal_power_in_watt"),
    ],
    "heating_system.scop_en14825_w35": [
        ("heating/air_source_heat_pump", "scop_en14825_w35"),
        ("heating/air_source_heat_pump_space_heating_only", "scop_en14825_w35"),
    ],
    "heating_system.scop_en14825_w55": [
        ("heating/air_source_heat_pump", "scop_en14825_w55"),
        ("heating/air_source_heat_pump_space_heating_only", "scop_en14825_w55"),
    ],
    "heating_system.storage_volume_in_liter": [
        ("heating/gas_condensing_boiler", "buffer_volume_in_liter"),
        ("heating/gas_conventional_boiler", "buffer_volume_in_liter"),
        ("heating/oil_boiler", "buffer_volume_in_liter"),
        ("heating/oil_condensing_boiler", "buffer_volume_in_liter"),
        ("heating/pellet_boiler", "buffer_volume_in_liter"),
        ("heating/wood_chip_boiler", "buffer_volume_in_liter"),
        ("heating/hydrogen_boiler", "buffer_volume_in_liter"),
        ("heating/air_source_heat_pump", "buffer_volume_in_liter"),
        ("heating/air_source_heat_pump_space_heating_only", "buffer_volume_in_liter"),
    ],
    "heat_distribution_system.design_flow_temperature_in_celsius": [
        ("heating/air_source_heat_pump", "flow_temperature_in_celsius"),
        ("heating/air_source_heat_pump_space_heating_only", "flow_temperature_in_celsius"),
    ],
    "hot_water_system.storage_volume_in_liter": [
        ("dhw/indirect_cylinder", "volume_in_liter"),
        ("dhw/stratified_cylinder", "volume_in_liter"),
    ],
    "photovoltaic_system.faces.power_in_watt": [
        ("pv/array", "power_in_watt"),
    ],
    "photovoltaic_system.faces.azimuth_in_degree": [
        ("pv/array", "azimuth_in_degree"),
    ],
    "photovoltaic_system.faces.tilt_in_degree": [
        ("pv/array", "tilt_in_degree"),
    ],
    "solar_thermal_system.faces.azimuth_in_degree": [
        ("heating/solar_thermal", "azimuth_in_degree"),
    ],
    "solar_thermal_system.faces.tilt_in_degree": [
        ("heating/solar_thermal", "tilt_in_degree"),
    ],
    "battery_system.capacity_in_kwh": [
        ("storage/battery", "capacity_in_kwh"),
    ],
    "battery_system.power_in_watt": [
        ("storage/battery", "power_in_watt"),
    ],
}


@pytest.mark.base
def test_every_request_bound_fits_an_assembly_parameter_range() -> None:
    """Catches a request bound the translator writes into an assembly parameter whose range no longer covers it."""
    library = Path(__file__).resolve().parents[2] / "energy_systems" / "assemblies"
    resolver = AssemblyResolver([library])
    checked: List[Tuple[str, str]] = []
    for item, targets in PAIRS.items():
        bound = Bounds.of_item(item, stage_zero=False)
        assert bound is not None, f"{item} has no bound"
        assert bound.low is not None and bound.high is not None, f"{item} still has an open end"
        for assembly_path, parameter in targets:
            declaration = resolver.resolve(assembly_path, "the range test").model.parameters.get(parameter)
            assert declaration is not None, f"{assembly_path} has no parameter '{parameter}'"
            assert declaration.range is not None, f"{assembly_path}.{parameter} has no range"
            low, high = declaration.range
            assert low <= bound.low, (
                f"{assembly_path}.{parameter} range [{low:g}, {high:g}] does not cover the request bound's low "
                f"{bound.low:g} of {item}"
            )
            assert high >= bound.high, (
                f"{assembly_path}.{parameter} range [{low:g}, {high:g}] does not cover the request bound's high "
                f"{bound.high:g} of {item}"
            )
            checked.append((assembly_path, parameter))
    assert len(checked) == sum(len(targets) for targets in PAIRS.values())
    assert len(checked) == 37


def _range(resolver: AssemblyResolver, assembly_path: str, parameter: str) -> Tuple[float, float]:
    """Return the declared ``(low, high)`` range of one assembly parameter."""
    declaration = resolver.resolve(assembly_path, "the range test").model.parameters.get(parameter)
    assert declaration is not None, f"{assembly_path} has no parameter '{parameter}'"
    assert declaration.range is not None, f"{assembly_path}.{parameter} has no range"
    return declaration.range


@pytest.mark.base
def test_derived_request_bounds_fit_their_assembly_ranges() -> None:
    """Catches a derived write (usable capacity, default power, summed PV, collector area) leaving its range."""
    library = Path(__file__).resolve().parents[2] / "energy_systems" / "assemblies"
    resolver = AssemblyResolver([library])
    capacity = Bounds.of_item("battery_system.capacity_in_kwh", stage_zero=False)
    power = Bounds.of_item("battery_system.power_in_watt", stage_zero=False)
    health = Bounds.of_item("battery_system.state_of_health_in_percent", stage_zero=False)
    assert capacity is not None and power is not None and health is not None
    assert capacity.low is not None and capacity.high is not None
    assert power.low is not None and power.high is not None
    assert health.low is not None and health.high is not None

    capacity_low, capacity_high = _range(resolver, "storage/battery", "capacity_in_kwh")
    power_low, power_high = _range(resolver, "storage/battery", "power_in_watt")
    usable_low = capacity.low * health.low / 100.0
    usable_high = capacity.high * health.high / 100.0
    assert capacity_low <= usable_low and capacity_high >= usable_high, (
        f"battery capacity range [{capacity_low:g}, {capacity_high:g}] does not cover usable "
        f"[{usable_low:g}, {usable_high:g}]"
    )
    default_power_low = capacity.low * BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR
    default_power_high = capacity.high * BatteryLaw.INVERTER_WATT_PER_KILOWATT_HOUR
    assert power_low <= default_power_low and power_high >= default_power_high, (
        f"battery power range [{power_low:g}, {power_high:g}] does not cover default power "
        f"[{default_power_low:g}, {default_power_high:g}]"
    )

    pv = Bounds.PV_FACE_POWER_IN_WATT
    assert pv.low is not None and pv.high is not None
    pv_low, pv_high = _range(resolver, "pv/array", "power_in_watt")
    assert pv_low <= pv.low and pv_high >= pv.high

    collector = Bounds.COLLECTOR_AREA_IN_M2
    assert collector.low is not None and collector.high is not None
    area_low, area_high = _range(resolver, "heating/solar_thermal", "area_in_m2")
    assert area_low <= collector.low and area_high >= collector.high

    room_bounds = Bounds.of_item("temperature_setpoints.heating_setpoint_in_celsius", stage_zero=False)
    assert room_bounds is not None and room_bounds.low is not None
    assert DesignDay.MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS == room_bounds.low
    for assembly_path in ("heating/air_source_heat_pump", "heating/air_source_heat_pump_space_heating_only"):
        flow_low, flow_high = _range(resolver, assembly_path, "flow_temperature_in_celsius")
        assert flow_low <= DesignDay.MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS
        assert flow_high >= DesignDay.MAXIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS


@pytest.mark.base
def test_auto_sizing_laws_stay_inside_their_declared_assembly_ranges() -> None:
    """Catches an AUTO buffer or battery sizing law resolving outside its parameter range at the box edges."""
    library = Path(__file__).resolve().parents[2] / "energy_systems" / "assemblies"
    resolver = AssemblyResolver([library])
    litres = SimpleHotWaterStorageConfig.LITRES_PER_KILOWATT_BY_SIZING_OPTION

    for assembly_path in ("heating/air_source_heat_pump", "heating/air_source_heat_pump_space_heating_only"):
        power_low, power_high = _range(resolver, assembly_path, "thermal_power_in_watt")
        buffer_low, buffer_high = _range(resolver, assembly_path, "buffer_volume_in_liter")
        rate = litres[HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_HEAT_PUMP]
        assert buffer_low <= power_low / 1000.0 * rate and buffer_high >= power_high / 1000.0 * rate, assembly_path

    boilers = {
        "heating/gas_condensing_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER,
        "heating/gas_conventional_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER,
        "heating/oil_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER,
        "heating/oil_condensing_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER,
        "heating/hydrogen_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER,
        "heating/pellet_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_PELLET_HEATING,
        "heating/wood_chip_boiler": HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_WOOD_CHIP_HEATING,
    }
    for assembly_path, option in boilers.items():
        power_low, power_high = _range(resolver, assembly_path, "power_in_watt")
        buffer_low, buffer_high = _range(resolver, assembly_path, "buffer_volume_in_liter")
        rate = litres[option]
        assert buffer_low <= power_low / 1000.0 * rate and buffer_high >= power_high / 1000.0 * rate, assembly_path

    pv_low, pv_high = _range(resolver, "pv/array", "power_in_watt")
    capacity_low, capacity_high = _range(resolver, "storage/battery", "capacity_in_kwh")
    battery_power_low, battery_power_high = _range(resolver, "storage/battery", "power_in_watt")
    assert BatteryConfig.CAPACITY_LAW is not None and BatteryConfig.INVERTER_POWER_LAW is not None
    for pv_power in (pv_low, pv_high):
        for yearly_consumption in (0.0, 1_000_000.0):
            resolved = BatteryConfig.preset_sized_to_pv("Battery").resolve(
                SizingContext(
                    household_electricity_consumption_in_kwh_per_year=yearly_consumption,
                    pv_peak_power_in_watt=(pv_power,),
                    technical_room_location=InstallationLocation.UNHEATED_SPACE,
                )
            )
            auto_capacity = concrete(resolved.custom_battery_capacity_generic_in_kilowatt_hour)
            auto_power = concrete(resolved.custom_pv_inverter_power_generic_in_watt)
            assert capacity_low <= auto_capacity <= capacity_high, (pv_power, yearly_consumption, auto_capacity)
            assert battery_power_low <= auto_power <= battery_power_high, (pv_power, yearly_consumption, auto_power)

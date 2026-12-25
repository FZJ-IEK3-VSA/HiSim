"""Pure write-provenance builders for every RenoVisor translator stage.

Each helper returns a :class:`~hisim.renovisor.roles.ProvenanceSpec`, or one per argument for a
constructor swap, so :class:`~hisim.renovisor.roles.RoleWriter` records how every written value
came from the request, including which source won or how competing sources combined.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple

from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.roles import ProvenanceSpec, WriteOrigin
from hisim.renovisor.vocabulary import ThermalElement

StatedLookup = Callable[[str], Any]


def _planned_path(measure_id: str, option: str) -> str:
    """Return the canonical source key for one planned measure option."""
    return f"package.measures[{measure_id}].options.{option}"


def _with_planned(
    stated: StatedLookup,
    inventory_path: str,
    measure_id: str,
    option: str,
    planned_options: Optional[Mapping[str, Any]],
) -> Tuple[Dict[str, Any], bool]:
    """Return ``(sources, from_plan)`` carrying the building leaf and any planned option."""
    sources: Dict[str, Any] = {inventory_path: stated(inventory_path)}
    if planned_options is not None and option in planned_options:
        sources[_planned_path(measure_id, option)] = planned_options[option]
        return sources, True
    return sources, False


def _overriding(stated_value: Any, name: str) -> str:
    """Return ``", overriding <name>"`` when the request states the value that loses, and nothing when it states none."""
    return f", overriding {name}" if stated_value is not None else ""


def building_constructor(stated: StatedLookup, code: str) -> Dict[str, ProvenanceSpec]:
    """Build provenance specs for the three ``Building.for_tabula_code`` constructor arguments."""
    code_sources = {
        InventoryPaths.COUNTRY: stated(InventoryPaths.COUNTRY),
        InventoryPaths.TABULA_BUILDING_TYPE: stated(InventoryPaths.TABULA_BUILDING_TYPE),
        InventoryPaths.CONSTRUCTION_YEAR: stated(InventoryPaths.CONSTRUCTION_YEAR),
        InventoryPaths.RETROFIT_STATUS: stated(InventoryPaths.RETROFIT_STATUS),
    }
    return {
        "building_code": ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            code_sources,
            f"Selected TABULA building code {code} from country, building type, construction year, and retrofit status.",
        ),
        "absolute_conditioned_floor_area_in_m2": ProvenanceSpec(
            WriteOrigin.REQUEST_DIRECT,
            {InventoryPaths.CONDITIONED_FLOOR_AREA: stated(InventoryPaths.CONDITIONED_FLOOR_AREA)},
            "Copied directly from the requested conditioned floor area.",
        ),
        "number_of_apartments": ProvenanceSpec(
            WriteOrigin.TRANSLATOR_CHOICE,
            {InventoryPaths.NUMBER_OF_APARTMENTS: stated(InventoryPaths.NUMBER_OF_APARTMENTS)},
            "Fixed to 1 dwelling by the translator for every building type.",
        ),
    }


def weather_constructor(
    stated: StatedLookup,
    site_path: str,
    site_value: Any,
    station: str,
    design_origin: str,
) -> Tuple[Dict[str, ProvenanceSpec], ProvenanceSpec]:
    """Build provenance for ``Weather.for_location`` arguments and ``PVSystem.location``."""
    sources: Dict[str, Any] = {InventoryPaths.COUNTRY: stated(InventoryPaths.COUNTRY)}
    if site_path != InventoryPaths.COUNTRY:
        sources[site_path] = site_value
    constructor = {
        "location": ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            dict(sources),
            f"Mapped {site_path} to catalogue weather station {station}.",
        ),
        "heating_reference_temperature_in_celsius": ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            dict(sources),
            f"Selected regional heating design temperature ({design_origin}).",
        ),
    }
    pv_location: ProvenanceSpec = ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        dict(sources),
        f"Labelled the PV array with the dwelling's weather station {station}.",
    )
    return constructor, pv_location


def occupancy_constructor(stated: StatedLookup, profile_name: str) -> Dict[str, ProvenanceSpec]:
    """Build provenance for ``Household.for_household`` constructor arguments."""
    return {
        "household": ProvenanceSpec(
            WriteOrigin.TRANSLATOR_CHOICE,
            {InventoryPaths.RESIDENTS: stated(InventoryPaths.RESIDENTS)},
            f"Selected the precomputed {profile_name} occupancy profile for every dwelling.",
        ),
        "data_acquisition_mode": ProvenanceSpec(
            WriteOrigin.TRANSLATOR_CHOICE,
            {},
            "Selected predefined profile acquisition mode for the precomputed occupancy profile.",
        ),
    }


def room_setpoint(
    stated: StatedLookup,
    inventory_path: str,
    planned_options: Optional[Mapping[str, Any]],
) -> ProvenanceSpec:
    """Build provenance for ``RoomThermostat.set_heating_temperature_in_celsius``."""
    sources, from_plan = _with_planned(
        stated, inventory_path, "temperature_setpoints", "heating_setpoint_in_celsius", planned_options
    )
    if from_plan:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DIRECT,
            sources,
            "Copied directly from the planned temperature_setpoints measure"
            f"{_overriding(sources[inventory_path], 'the building inventory heating setpoint')}.",
        )
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DIRECT,
        sources,
        "Copied directly from the building inventory heating setpoint.",
    )


def element_u_value(
    stated: StatedLookup,
    element: ThermalElement,
    u_path: str,
    written_by_measure: bool,
    layers: Sequence[Any],
    planned_opening: Optional[Mapping[str, Any]],
) -> ProvenanceSpec:
    """Build provenance for a building element's U-value, showing competing inventory and measure sources."""
    sources: Dict[str, Any] = {u_path: stated(u_path)}
    if not written_by_measure:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DIRECT,
            sources,
            f"Copied directly from the building inventory {element.value} U-value.",
        )
    matching_layers = [layer for layer in layers if layer.element is element]
    if matching_layers:
        measure_names = []
        for layer in matching_layers:
            sources[f"package.measures[{layer.measure_id}]"] = {
                "thickness_in_mm": layer.thickness_in_mm,
                "thermal_conductivity_w_mk": layer.material.thermal_conductivity_w_mk,
            }
            measure_names.append(layer.measure_id)
        joined = ", ".join(measure_names)
        base_desc = "stated inventory U-value" if sources[u_path] is not None else "TABULA archetype U-value"
        return ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            sources,
            f"Combined the {base_desc} with package insulation measure(s) ({joined}) in thermal resistance series.",
        )
    opening_measure = "windows" if element is ThermalElement.WINDOW else "external_doors"
    if planned_opening is not None:
        sources[f"package.measures[{opening_measure}].options"] = dict(planned_opening)
        direct = planned_opening.get("u_value_in_watt_per_m2_per_kelvin") is not None
        if not direct and element is ThermalElement.DOOR:
            sources[InventoryPaths.COUNTRY] = stated(InventoryPaths.COUNTRY)  # its grant requirement caps the door's U-value
        origin = WriteOrigin.REQUEST_DIRECT if direct else WriteOrigin.REQUEST_CONVERTED
        rule = (
            f"Copied directly from the planned {opening_measure} measure's stated U-value"
            if direct
            else f"Derived {element.value} U-value from the planned {opening_measure} measure, which states none"
        ) + f"{_overriding(sources[u_path], 'the building inventory U-value')}."
        return ProvenanceSpec(origin, sources, rule)
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        f"Updated {element.value} U-value from an applied package measure.",
    )


def element_area(stated: StatedLookup, element: ThermalElement, area_path: str) -> ProvenanceSpec:
    """Build provenance for a building element's area."""
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DIRECT,
        {area_path: stated(area_path)},
        f"Copied directly from the building inventory {element.value} area.",
    )


def boiler_type_write(
    stated: StatedLookup,
    inventory_path: str,
    planned_options: Optional[Mapping[str, Any]],
    generator_word: str,
    boiler_type: str,
) -> ProvenanceSpec:
    """Build provenance for re-typing a twin boiler's ``boiler_type``."""
    sources, from_plan = _with_planned(stated, inventory_path, "heating_system", "type_of_system", planned_options)
    winner = "planned heating_system" if from_plan else "building inventory heating_system"
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        f"Mapped {winner} generator {generator_word!r} to HiSim boiler_type {boiler_type!r}.",
    )


def boiler_installation_year(stated: StatedLookup, path: str) -> ProvenanceSpec:
    """Build provenance for the kept boiler's ``installation_year``."""
    return ProvenanceSpec(WriteOrigin.REQUEST_DIRECT, {path: stated(path)}, "Copied directly from the existing boiler's installation year.")


def lpg_supply(stated: StatedLookup, inventory_path: str, planned_options: Optional[Mapping[str, Any]]) -> ProvenanceSpec:
    """Build provenance for the gas meter's ``gas_supply`` of a house that burns liquefied petroleum gas from a tank."""
    sources, _ = _with_planned(stated, inventory_path, "heating_system", "type_of_system", planned_options)
    sources[InventoryPaths.COUNTRY] = stated(InventoryPaths.COUNTRY)
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        "Set the gas meter to a tank of liquefied petroleum gas, which this generator burns in this country.",
    )


def emitter_system(
    stated: StatedLookup,
    occurrence_key: str,
    option_path: str,
    planned_options: Optional[Mapping[str, Any]],
    defaulted: bool,
    requested_word: str,
    member_name: str,
) -> ProvenanceSpec:
    """Build provenance for ``HeatDistributionController.heating_system``."""
    if defaulted:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DEFAULT,
            {occurrence_key: stated(occurrence_key)},
            f"Defaulted unstated emitter system to conventional radiators ({member_name}).",
        )
    sources, from_plan = _with_planned(
        stated, option_path, "heat_distribution_system", "type_of_system", planned_options
    )
    winner = "planned heat_distribution_system" if from_plan else "building inventory heat_distribution_system"
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        f"Mapped {winner} emitter type {requested_word!r} to HiSim member {member_name}.",
    )


def heating_rating(
    stated: StatedLookup,
    option: str,
    planned_options: Optional[Mapping[str, Any]],
    *,
    converted_rule: Optional[str] = None,
) -> ProvenanceSpec:
    """Build provenance for a direct or converted ``heating_system`` rating option."""
    inventory_path = InventoryPaths.occurrence_option("heating_system", option)
    sources, from_plan = _with_planned(stated, inventory_path, "heating_system", option, planned_options)
    if converted_rule is not None:
        return ProvenanceSpec(WriteOrigin.REQUEST_CONVERTED, sources, converted_rule)
    rule = (
        f"Copied directly from planned heating_system.{option}{_overriding(sources[inventory_path], 'the building inventory')}."
        if from_plan
        else f"Copied directly from building inventory heating_system.{option}."
    )
    return ProvenanceSpec(WriteOrigin.REQUEST_DIRECT, sources, rule)


def heat_pump_output(
    stated: StatedLookup,
    chosen_option: str,
    all_options: Sequence[str],
    planned_options: Optional[Mapping[str, Any]],
    rating_flow_in_celsius: float,
    competing_count: int,
) -> ProvenanceSpec:
    """Build provenance for ``MoreAdvancedHeatPumpHPLib.set_thermal_output_power_in_watt``."""
    sources: Dict[str, Any] = {}
    from_plan = False
    for option in all_options:
        inv_path = InventoryPaths.occurrence_option("heating_system", option)
        sources[inv_path] = stated(inv_path)
        if planned_options is not None and option in planned_options:
            sources[_planned_path("heating_system", option)] = planned_options[option]
            if option == chosen_option:
                from_plan = True
    winner = f"planned heating_system.{chosen_option}" if from_plan else f"building inventory heating_system.{chosen_option}"
    if competing_count > 1:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            sources,
            f"Selected {winner} over the competing heat-pump output rating because its application temperature is nearer {rating_flow_in_celsius:.1f} °C.",
        )
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DIRECT,
        sources,
        f"Copied directly from {winner}.",
    )


def pv_orientation(
    stated: StatedLookup,
    key: str,
    planned_options: Optional[Mapping[str, Any]],
    *,
    is_tilt: bool,
    stated_value: Optional[float],
    record_count: int,
    roof_shape_stated: Optional[str],
    effective_shape: str,
) -> ProvenanceSpec:
    """Build provenance for PV azimuth or tilt, resolving faces vs ``roof.shape``."""
    faces_path = f"{key}.faces"
    sources, from_plan = _with_planned(stated, faces_path, "photovoltaic_system", "faces", planned_options)
    if is_tilt:
        sources[InventoryPaths.ROOF_SHAPE] = roof_shape_stated
    winner = "planned photovoltaic_system.faces" if from_plan else "building inventory photovoltaic_system.faces"
    if stated_value is not None:
        origin = WriteOrigin.REQUEST_DIRECT if record_count <= 1 else WriteOrigin.REQUEST_CONVERTED
        extra = _overriding(roof_shape_stated, "roof.shape") if is_tilt else ""
        detail = (
            f"Copied directly from the single {winner} record{extra}."
            if record_count <= 1
            else f"Selected orientation of the largest {winner} record{extra}."
        )
        return ProvenanceSpec(origin, sources, detail)
    if is_tilt and roof_shape_stated is not None:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            sources,
            f"Derived PV tilt from roof.shape={roof_shape_stated!r} because no PV face record stated a tilt.",
        )
    if is_tilt:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DEFAULT,
            sources,
            f"Defaulted PV tilt for an assumed {effective_shape} roof because neither PV faces nor roof.shape stated one.",
        )
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DEFAULT,
        sources,
        "Defaulted unstated PV azimuth to 180 degrees (due south).",
    )


def pv_power(
    stated: StatedLookup,
    key: str,
    planned_options: Optional[Mapping[str, Any]],
    *,
    absent: bool,
    record_count: int,
) -> ProvenanceSpec:
    """Build provenance for ``PVSystem.power_in_watt``."""
    if absent:
        return ProvenanceSpec(
            WriteOrigin.TRANSLATOR_CHOICE,
            {key: stated(key)},
            "Pinned PV power to 0 W because the house has no PV system and the grouped twin always wires a PVSystem.",
        )
    faces_path = f"{key}.faces"
    sources, from_plan = _with_planned(stated, faces_path, "photovoltaic_system", "faces", planned_options)
    winner = "planned photovoltaic_system.faces" if from_plan else "building inventory photovoltaic_system.faces"
    if record_count <= 1:
        return ProvenanceSpec(WriteOrigin.REQUEST_DIRECT, sources, f"Copied directly from the single {winner} record's peak power.")
    return ProvenanceSpec(WriteOrigin.REQUEST_CONVERTED, sources, f"Summed the peak power across all {record_count} {winner} records.")


def battery_capacity(
    stated: StatedLookup,
    planned_options: Optional[Mapping[str, Any]],
    *,
    capacity_from_request: bool,
    capacity_from_power: bool,
    health_in_percent: Optional[float],
    arithmetic: Optional[str],
    sizing_rule: Optional[str],
) -> ProvenanceSpec:
    """Build provenance for ``Battery.custom_battery_capacity_generic_in_kilowatt_hour``."""
    cap_path = InventoryPaths.occurrence_option("battery_system", "capacity_in_kwh")
    soh_path = InventoryPaths.occurrence_option("battery_system", "state_of_health_in_percent")
    sources, from_plan = _with_planned(stated, cap_path, "battery_system", "capacity_in_kwh", planned_options)
    sources[soh_path] = stated(soh_path)
    if planned_options is not None and "state_of_health_in_percent" in planned_options:
        sources[_planned_path("battery_system", "state_of_health_in_percent")] = planned_options["state_of_health_in_percent"]
    if capacity_from_power:
        pow_path = InventoryPaths.occurrence_option("battery_system", "power_in_watt")
        sources[pow_path] = stated(pow_path)
        if planned_options is not None and "power_in_watt" in planned_options:
            sources[_planned_path("battery_system", "power_in_watt")] = planned_options["power_in_watt"]
    winner = "planned battery_system" if from_plan else "building inventory battery_system"
    if health_in_percent is not None and arithmetic is not None:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            sources,
            f"Scaled rated {winner} capacity by state_of_health_in_percent ({arithmetic}).",
        )
    if capacity_from_request and not capacity_from_power:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DIRECT,
            sources,
            f"Copied directly from {winner} capacity_in_kwh (state_of_health_in_percent unstated, treated as 100%).",
        )
    origin = WriteOrigin.REQUEST_CONVERTED if capacity_from_power else WriteOrigin.REQUEST_DEFAULT
    return ProvenanceSpec(origin, sources, sizing_rule or f"Sized {winner} capacity from the translator's battery sizing rule.")


def battery_power(
    stated: StatedLookup,
    planned_options: Optional[Mapping[str, Any]],
    *,
    stated_power: bool,
) -> ProvenanceSpec:
    """Build provenance for ``Battery.custom_pv_inverter_power_generic_in_watt``."""
    pow_path = InventoryPaths.occurrence_option("battery_system", "power_in_watt")
    sources, from_plan = _with_planned(stated, pow_path, "battery_system", "power_in_watt", planned_options)
    if stated_power:
        winner = "planned battery_system" if from_plan else "building inventory battery_system"
        return ProvenanceSpec(WriteOrigin.REQUEST_DIRECT, sources, f"Copied directly from {winner} power_in_watt.")
    cap_path = InventoryPaths.occurrence_option("battery_system", "capacity_in_kwh")
    sources[cap_path] = stated(cap_path)
    if planned_options is not None and "capacity_in_kwh" in planned_options:
        sources[_planned_path("battery_system", "capacity_in_kwh")] = planned_options["capacity_in_kwh"]
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DEFAULT,
        sources,
        "Defaulted unstated battery inverter power to 0.5 C (500 W per kWh of rated capacity).",
    )


def solar_orientation(
    stated: StatedLookup,
    key: str,
    planned_options: Optional[Mapping[str, Any]],
    *,
    is_tilt: bool,
    stated_value: Optional[float],
    record_count: int,
    roof_shape_stated: Optional[str],
    effective_shape: str,
) -> ProvenanceSpec:
    """Build provenance for solar-thermal azimuth or tilt, resolving faces vs ``roof.shape``."""
    faces_path = f"{key}.faces"
    sources, from_plan = _with_planned(stated, faces_path, "solar_thermal_system", "faces", planned_options)
    if is_tilt:
        sources[InventoryPaths.ROOF_SHAPE] = roof_shape_stated
    winner = "planned solar_thermal_system.faces" if from_plan else "building inventory solar_thermal_system.faces"
    if stated_value is not None:
        origin = WriteOrigin.REQUEST_DIRECT if record_count <= 1 else WriteOrigin.REQUEST_CONVERTED
        extra = _overriding(roof_shape_stated, "roof.shape") if is_tilt else ""
        detail = (
            f"Copied directly from the single {winner} record{extra}."
            if record_count <= 1
            else f"Selected orientation of the largest {winner} record{extra}."
        )
        return ProvenanceSpec(origin, sources, detail)
    if is_tilt and roof_shape_stated is not None:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_CONVERTED,
            sources,
            f"Derived solar-thermal tilt from roof.shape={roof_shape_stated!r} because no collector face record stated a tilt.",
        )
    if is_tilt:
        return ProvenanceSpec(
            WriteOrigin.REQUEST_DEFAULT,
            sources,
            f"Defaulted solar-thermal tilt for an assumed {effective_shape} roof because neither faces nor roof.shape stated one.",
        )
    return ProvenanceSpec(
        WriteOrigin.REQUEST_DEFAULT,
        sources,
        "Defaulted unstated solar-thermal azimuth to 180 degrees (due south).",
    )


def emitter_design_load(stated: StatedLookup) -> ProvenanceSpec:
    """Build provenance for ``HeatDistributionController.emitter_design_load_in_watt``."""
    return ProvenanceSpec(
        WriteOrigin.TRANSLATOR_CHOICE,
        {
            InventoryPaths.CONDITIONED_FLOOR_AREA: stated(InventoryPaths.CONDITIONED_FLOOR_AREA),
            InventoryPaths.CONSTRUCTION_YEAR: stated(InventoryPaths.CONSTRUCTION_YEAR),
        },
        "Pinned kept emitters to the unrenovated base house's computed design heating load.",
    )


def emitter_design_supply_class(
    stated: StatedLookup, planned_options: Optional[Mapping[str, Any]], class_name: str, source_desc: str
) -> ProvenanceSpec:
    """Build provenance for ``HeatDistributionController.emitter_design_supply_class``.

    Args:
        stated: Looks up a value of the request.
        planned_options: The options of the planned heat generator, when the emitters are designed for it. None for
            emitters the house keeps, which were designed for the generator it has.
        class_name: The class written.
        source_desc: Which generator the emitters are designed for, in words.
    """
    gen_path = InventoryPaths.occurrence_option("heating_system", "type_of_system")
    sources, _ = _with_planned(stated, gen_path, "heating_system", "type_of_system", planned_options)
    return ProvenanceSpec(
        WriteOrigin.TRANSLATOR_CHOICE,
        sources,
        f"Selected emitter design-supply class {class_name} ({source_desc}).",
    )


def heat_pump_flow_temperature(stated: StatedLookup, path: str) -> ProvenanceSpec:
    """Build provenance for ``MoreAdvancedHeatPumpHPLib.flow_temperature_in_celsius``."""
    return ProvenanceSpec(
        WriteOrigin.TRANSLATOR_CHOICE,
        {path: stated(path)},
        "Rated the heat pump at the supply temperature its emitters need on the design day.",
    )


def dhw_storage_volume(stated: StatedLookup, path: str, planned_options: Optional[Mapping[str, Any]]) -> ProvenanceSpec:
    """Build provenance for ``DHWStorage.volume_heating_water_storage_in_liter``."""
    sources, _ = _with_planned(stated, path, "hot_water_system", "storage_volume_in_liter", planned_options)
    return ProvenanceSpec(WriteOrigin.REQUEST_DIRECT, sources, "Copied directly from the stated domestic hot-water storage volume.")


def tank_insulation(stated: StatedLookup, key: str, planned: bool) -> ProvenanceSpec:
    """Build provenance for ``DHWStorage.heat_transfer_coefficient_in_watt_per_m2_per_kelvin``."""
    sources: Dict[str, Any] = {key: stated(key)}
    if planned:
        sources["package.measures[hot_water_tank_and_pipe_insulation]"] = {}
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        "Halved the DHW storage heat-transfer coefficient for an insulated tank.",
    )


def battery_present(
    stated: StatedLookup, key: str, planned_options: Optional[Mapping[str, Any]], present: bool
) -> ProvenanceSpec:
    """Build provenance for ``variants.electricity_management``."""
    sources: Dict[str, Any] = {key: stated(key)}
    if planned_options is not None:
        sources["package.measures[battery_system]"] = dict(planned_options)
    rule = (
        "Selected ems_with_battery because the house has a battery."
        if present
        else "Selected metered_directly because the house has no battery."
    )
    return ProvenanceSpec(WriteOrigin.TRANSLATOR_CHOICE, sources, rule)


def solar_area(stated: StatedLookup, faces_path: str, planned_options: Optional[Mapping[str, Any]]) -> ProvenanceSpec:
    """Build provenance for ``SolarThermalSystem.area_m2``."""
    sources: Dict[str, Any] = {
        faces_path: stated(faces_path),
        InventoryPaths.ROOF_FACES: stated(InventoryPaths.ROOF_FACES),
    }
    if planned_options is not None and "faces" in planned_options:
        sources[_planned_path("solar_thermal_system", "faces")] = planned_options["faces"]
    return ProvenanceSpec(
        WriteOrigin.REQUEST_CONVERTED,
        sources,
        "Summed collector areas from the solar-thermal face records and matching roof faces.",
    )

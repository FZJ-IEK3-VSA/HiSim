"""The TABULA building derivation, the model parameters computed from its description, and refusal R7.

The derivation turns a configuration naming a TABULA code into a building description whose source names the code, the
heat capacity class and every override that acted. ``BuildingModelParameters`` computes the model parameters from that
description alone, its window geometries among them, and a building whose opaque conductance does
not lie strictly between 0 and the mass conductance h_ms · A_m is refused (R7).
"""

import copy
import dataclasses
import math
from typing import Any, Dict, Type

import pytest

from hisim.components.building import Building, BuildingConfig, BuildingModelParameters, WindowDescription
from hisim.components.building.envelope import EnvelopeRadiationParameters
from hisim.components.building.solar_gains import WindowGeometry
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.components.building.tabula_derivation import HeatCapacityClass, TabulaBuildingDerivation
from tests.test_building_one_day_snapshot import OneDaySnapshot

#: The default German single-family home, 121.2 m² in its TABULA row.
GERMAN_SINGLE_FAMILY_HOME = "DE.N.SFH.05.Gen.ReEx.001.002"
#: An Austrian apartment block whose row states no opaque element, so its opaque conductance is 0 W/K.
ROW_WITHOUT_OPAQUE_ELEMENTS = "AT.N.AB.05.Gen.ReEx.001.001"
#: The default home's windows as ``Building.get_windows`` assembled them before it took them from the description:
#: south, east, north, west at 90°, horizontal at 0° without azimuth, the row's areas and the row's optics
#: ``F_f``, ``g_gl_n``, ``F_w`` and ``F_sh_vert``. These seven numbers per window are the solar-gains cache key.
DEFAULT_HOME_WINDOW_GEOMETRIES = (
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=180.0,
        area_in_m2=6.3,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=90.0,
        area_in_m2=5.7,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=0.0,
        area_in_m2=4.1,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=90.0,
        azimuth_angle_in_degrees=270.0,
        area_in_m2=8.9,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
    WindowGeometry(
        tilt_angle_in_degrees=0.0,
        azimuth_angle_in_degrees=None,
        area_in_m2=0.0,
        frame_area_fraction_reduction_factor=0.3,
        glass_solar_transmittance=0.6,
        nonperpendicular_reduction_factor=0.9,
        external_shading_vertical_reduction_factor=0.6,
    ),
)


def _config(building_code: str = GERMAN_SINGLE_FAMILY_HOME, **overrides: Any) -> BuildingConfig:
    """Return the configuration of a TABULA building with the design outside temperature set, plus overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    config.heating_reference_temperature_in_celsius = -7.0
    return dataclasses.replace(config, **overrides)


@pytest.mark.base
def test_the_derivation_gives_the_description_the_model_parameters_use() -> None:
    """Fails if ``TabulaBuildingDerivation`` and ``BuildingModelParameters`` derive different descriptions."""
    config = _config()
    assert TabulaBuildingDerivation(config).description == config.model_parameters().description


@pytest.mark.base
def test_the_source_names_code_and_class_and_nothing_else_without_overrides() -> None:
    """Fails if the source of a plain TABULA building names an override that did not act."""
    assert TabulaBuildingDerivation(_config()).description.source == f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class medium"


@pytest.mark.base
def test_the_source_names_every_override_that_acted_in_the_fixed_order() -> None:
    """Fails if an override is missing from the source, or the order depends on how the configuration was written."""
    config = _config(facade_u_value_in_watt_per_m2_per_kelvin=0.2, number_of_apartments=2, building_heat_capacity_class="heavy")
    assert TabulaBuildingDerivation(config).description.source == (
        f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class heavy, number_of_apartments = 2, "
        "facade_u_value_in_watt_per_m2_per_kelvin = 0.2"
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("heat_capacity_class", "capacity_in_joule_per_m2_per_kelvin", "mass_area_per_floor_area"),
    [("very light", 80e3, 2.5), ("light", 110e3, 2.5), ("medium", 165e3, 2.5), ("heavy", 260e3, 3.0), ("very heavy", 370e3, 3.5)],
)
def test_the_heat_capacity_class_decides_the_thermal_mass(
    heat_capacity_class: str, capacity_in_joule_per_m2_per_kelvin: float, mass_area_per_floor_area: float
) -> None:
    """Fails if a class of the configuration is unknown to the derivation or gets another class's numbers of ISO 13790, table 12."""
    description = TabulaBuildingDerivation(_config(building_heat_capacity_class=heat_capacity_class)).description

    floor_area_in_m2 = description.conditioned_floor_area_in_m2
    assert description.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin == capacity_in_joule_per_m2_per_kelvin * floor_area_in_m2
    assert description.effective_mass_area_in_m2 == floor_area_in_m2 * mass_area_per_floor_area


@pytest.mark.base
def test_an_unknown_heat_capacity_class_is_refused_by_name() -> None:
    """Fails if a typing error in the class passes or is refused without naming it."""
    with pytest.raises(ValueError, match="building_heat_capacity_class 'havy', but a TABULA building needs one of"):
        TabulaBuildingDerivation(_config(building_heat_capacity_class="havy"))


@pytest.mark.base
def test_a_derived_value_out_of_range_is_refused_with_the_code() -> None:
    """Fails if a negative area override reaches the model parameters, or its refusal does not name the TABULA code."""
    with pytest.raises(ValueError, match=rf"^TABULA building {GERMAN_SINGLE_FAMILY_HOME}: OpaqueElementDescription\.area_in_m2 must be >= 0"):
        TabulaBuildingDerivation(_config(facade_area_in_m2=-1.0))


@pytest.mark.base
def test_the_default_home_has_five_solar_windows_from_its_row() -> None:
    """Fails if the solar windows of the default home differ from its TABULA row's directions, areas and optics."""
    optics = {
        "frame_area_fraction_reduction_factor": 0.3,
        "glass_solar_transmittance": 0.6,
        "nonperpendicular_reduction_factor": 0.9,
        "external_shading_vertical_reduction_factor": 0.6,
    }
    assert TabulaBuildingDerivation(_config()).description.solar_windows == (
        WindowDescription(area_in_m2=6.3, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=180.0, **optics),
        WindowDescription(area_in_m2=5.7, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=90.0, **optics),
        WindowDescription(area_in_m2=4.1, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=0.0, **optics),
        WindowDescription(area_in_m2=8.9, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=270.0, **optics),
        WindowDescription(area_in_m2=0.0, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=None, **optics),
    )


@pytest.mark.base
def test_the_window_geometries_are_the_former_ones() -> None:
    """Fails if a geometry, and with it the solar-gains cache key, differs from what the Building assembled before."""
    assert _config().model_parameters().window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES


@pytest.mark.base
def test_the_geometries_of_a_description_are_its_solar_windows_in_order() -> None:
    """Fails if a number of a window is lost or swapped, or a building of two windows does not give two geometries."""
    default_windows = TabulaBuildingDerivation(_config()).description.solar_windows
    south_window = dataclasses.replace(default_windows[0], area_in_m2=2.0, tilt_angle_in_degrees=45.0, frame_area_fraction_reduction_factor=0.25)
    description = dataclasses.replace(TabulaBuildingDerivation(_config()).description, solar_windows=(default_windows[4], south_window))

    assert BuildingModelParameters.window_geometries_of_description(description) == (
        DEFAULT_HOME_WINDOW_GEOMETRIES[4],
        dataclasses.replace(DEFAULT_HOME_WINDOW_GEOMETRIES[0], area_in_m2=2.0, tilt_angle_in_degrees=45.0, frame_area_fraction_reduction_factor=0.25),
    )


@pytest.mark.base
def test_the_building_reports_the_window_area_of_the_model_parameters() -> None:
    """Fails if the ``Building`` adds up its windows from anywhere else than the description."""
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    assert building.model_parameters.window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES
    assert building.total_scaled_windows_area == 25.0


@pytest.mark.base
def test_a_surcharge_of_zero_stays_zero_only_where_the_corrections_file_confirms_it() -> None:
    """Fails if a confirmed 0 becomes 0.1 W/(m2 K), or if any other row with a 0 keeps it."""
    column = "delta_U_ThermalBridging"
    frame = TabulaBuildingDerivation.read_housing_reference_dataframe()
    codes_with_zero = set(frame.loc[frame[column] == 0, "Code_BuildingVariant"])
    confirmed_codes = {cell.building_code for cell in TabulaCorrections.shipped().cells if cell.column == column and cell.corrected_value == 0}
    assert len(confirmed_codes) >= 8 and confirmed_codes <= codes_with_zero
    unconfirmed_codes = sorted(code for code in codes_with_zero - confirmed_codes if code.startswith("DE.N."))[:3]
    assert len(unconfirmed_codes) == 3

    for building_code in confirmed_codes:
        parameters = _config(building_code).model_parameters()
        assert parameters.description.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.0
        assert parameters.heat_conductance_thermal_bridging_in_watt_per_kelvin == 0.0
    for building_code in unconfirmed_codes:
        assert TabulaBuildingDerivation(_config(building_code)).description.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == 0.1


@pytest.mark.base
@pytest.mark.parametrize("floor_area_in_m2", [None, 250.0])
def test_the_ventilation_conductance_is_air_heat_capacity_times_air_changes_times_volume(floor_area_in_m2: object) -> None:
    """Fails if V is not the room height times the floor area, or H_ve = 0.34 Wh/(m³K) · (n_use + n_inf) · V changes order."""
    information = _config(absolute_conditioned_floor_area_in_m2=floor_area_in_m2).model_parameters()
    row = TabulaBuildingDerivation.lookup_row(GERMAN_SINGLE_FAMILY_HOME)
    description = information.description
    assert description.conditioned_air_volume_in_m3 == float(row["h_room"].values[0]) * description.conditioned_floor_area_in_m2
    assert information.heat_conductance_ventilation_in_watt_per_kelvin == 0.34 * (
        float(row["n_air_use"].values[0]) + float(row["n_air_infiltration"].values[0])
    ) * description.conditioned_air_volume_in_m3


@pytest.mark.base
@pytest.mark.parametrize("opaque_conductance_in_watt_per_kelvin", [0.0, -1.0, 100.0, 100.5])
def test_r7_refuses_an_opaque_conductance_outside_the_open_interval(opaque_conductance_in_watt_per_kelvin: float) -> None:
    """Fails if H_tr,op of 0, below 0, equal to or above H_tr,ms passes, or the refusal does not name both and the building."""
    with pytest.raises(ValueError, match=rf"H_tr,op = {opaque_conductance_in_watt_per_kelvin!r} W/K .* H_tr,ms = h_ms \* A_m = 100\.0 W/K.*building: house"):
        BuildingModelParameters.refuse_an_opaque_conductance_outside_the_network(
            opaque_conductance_in_watt_per_kelvin=opaque_conductance_in_watt_per_kelvin,
            mass_conductance_in_watt_per_kelvin=100.0,
            source="house",
        )


@pytest.mark.base
def test_r7_passes_an_opaque_conductance_inside_the_open_interval() -> None:
    """Fails if an H_tr,op strictly between 0 and H_tr,ms is refused."""
    BuildingModelParameters.refuse_an_opaque_conductance_outside_the_network(
        opaque_conductance_in_watt_per_kelvin=99.9, mass_conductance_in_watt_per_kelvin=100.0, source="house"
    )


@pytest.mark.base
def test_r7_refuses_a_tabula_row_without_opaque_elements() -> None:
    """Fails if a TABULA code whose opaque conductance is 0 W/K builds a network with an infinite H_tr,em."""
    with pytest.raises(ValueError, match=rf"H_tr,op = 0\.0 W/K .*building: TABULA {ROW_WITHOUT_OPAQUE_ELEMENTS}"):
        _config(ROW_WITHOUT_OPAQUE_ELEMENTS).model_parameters()


@pytest.mark.base
@pytest.mark.parametrize("u_value", [0.0, 1000.0])
def test_r7_refuses_opaque_u_value_overrides_that_leave_the_interval(u_value: float) -> None:
    """Fails if opaque U-values of 0 or of 1000 W/(m²K) on floor, wall and roof reach the 5R1C network."""
    overrides: Dict[str, Any] = {f"{element}_u_value_in_watt_per_m2_per_kelvin": u_value for element in ("floor", "facade", "roof")}
    with pytest.raises(ValueError, match=r"must lie strictly between 0 and H_tr,ms"):
        _config(**overrides).model_parameters()


@pytest.mark.base
def test_the_internal_surface_never_gets_a_negative_share_of_the_gains() -> None:
    """Fails if sunshine could cool the internal surface, or if a share of exactly nothing is refused."""
    refuse = BuildingModelParameters.refuse_gains_that_leave_nothing_for_the_internal_surface
    refuse(mass_share_of_the_internal_surface=0.75, share_lost_through_windows=0.25, source="a house")
    with pytest.raises(ValueError, match=r"negative share; .*; building: a house$"):
        refuse(mass_share_of_the_internal_surface=0.998, share_lost_through_windows=0.007, source="a house")


@pytest.mark.base
def test_the_azimuths_of_the_window_directions_cannot_be_changed() -> None:
    """Fails if a direction's azimuth can be replaced at run time, which would turn the windows of every TABULA building."""
    with pytest.raises(TypeError):
        TabulaBuildingDerivation.WINDOW_DIRECTION_AZIMUTHS_IN_DEGREES["South"] = 0.0  # type: ignore[index]  # the refused assignment is the case under test


@pytest.mark.base
def test_the_model_parameters_need_nothing_but_the_description() -> None:
    """Fails if the model parameters of the default home differ from those worked out by hand from the numbers of its row.

    Transmission: door 2.1 · 1.3, window 27.1 · 1.3, wall 141.2 · 0.234 + 8.7 · 0.213 · 0, floor 115.8 · 0.311 · 0.5, roof
    168.9 · 0.41 and 0.1 on 463.8 m² of envelope are 204.6367 W/K. Ventilation: 0.34 · 0.6 · 2.5 · 121.2 = 61.812 W/K. The
    heating load is their sum times 29 K. The sky term is 0.04 · 4.5 · 11 = 1.98 K times U · A · F_r, summed over the wall
    against the air, the roof at 35°, the 25 m² of windows by direction and the door.
    """
    parameters = BuildingModelParameters(
        TabulaBuildingDerivation(_config()).description,
        heating_reference_temperature_in_celsius=-7.0,
        envelope_radiation_parameters=EnvelopeRadiationParameters(),
    )

    assert parameters.tabula_facts is None
    assert parameters.total_heat_conductance_transmission == pytest.approx(204.6367)
    assert parameters.total_heat_conductance_ventilation == pytest.approx(61.812)
    assert parameters.max_thermal_building_demand_in_watt == pytest.approx((204.6367 + 61.812) * 29.0)
    roof_view_factor = (1.0 + math.cos(math.radians(35.0))) / 2.0
    assert parameters.sky_radiation_loss_in_watt == pytest.approx(
        1.98 * (0.5 * 141.2 * 0.234 + roof_view_factor * 168.9 * 0.41 + 0.5 * 25.0 * 1.3 + 0.5 * 2.1 * 1.3)
    )
    assert parameters.window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES


@pytest.mark.base
@pytest.mark.parametrize(
    ("stated", "error", "message"),
    [
        ({"heating_reference_temperature_in_celsius": math.nan}, ValueError, "heating_reference_temperature_in_celsius must be a finite number"),
        ({"heating_reference_temperature_in_celsius": 22.0}, ValueError, r"heating_reference_temperature_in_celsius must be in \(-273.15, 22\)"),
        ({"heating_reference_temperature_in_celsius": "-7"}, TypeError, "heating_reference_temperature_in_celsius must be a number"),
        ({"max_thermal_building_demand_in_watt": math.nan}, ValueError, "max_thermal_building_demand_in_watt must be a finite number"),
        ({"max_thermal_building_demand_in_watt": 0.0}, ValueError, "max_thermal_building_demand_in_watt must be > 0"),
        ({"max_thermal_building_demand_in_watt": -5000.0}, ValueError, "max_thermal_building_demand_in_watt must be > 0"),
        (
            {"max_thermal_building_demand_in_watt": 5000.0, "heating_reference_temperature_in_celsius": math.inf},
            ValueError, "heating_reference_temperature_in_celsius must be a finite number",
        ),
    ],
)
def test_a_number_that_gives_no_heating_load_is_refused(stated: Dict[str, Any], error: Type[Exception], message: str) -> None:
    """Fails if such a number passes: every heater, tank and heat pump would be sized for no load, a negative one or NaN."""
    with pytest.raises(error, match=message):
        _config(**stated).model_parameters()


@pytest.mark.base
def test_the_facts_of_another_building_are_refused() -> None:
    """Fails if the report and the TABULA reference value could describe another house than the one that is computed."""
    description = TabulaBuildingDerivation(_config()).description
    other = TabulaBuildingDerivation(_config("DE.N.SFH.11.Gen.ReEx.001.002")).tabula_facts
    without_windows = dataclasses.replace(description, solar_windows=())

    for stated, facts in ((description, other), (without_windows, TabulaBuildingDerivation(_config()).tabula_facts)):
        with pytest.raises(ValueError, match=rf"derived for .*, and the description's source is 'TABULA {GERMAN_SINGLE_FAMILY_HOME}"):
            BuildingModelParameters(
                stated, heating_reference_temperature_in_celsius=-7.0,
                envelope_radiation_parameters=EnvelopeRadiationParameters(), tabula_facts=facts,
            )


@pytest.mark.base
def test_a_row_of_another_code_is_refused() -> None:
    """Fails if an Irish row passes for a German house, which would get its walls from the one and its door from the other."""
    irish_row = TabulaBuildingDerivation.lookup_row("IE.N.TH.04.Gen.ReEx.001.001")
    with pytest.raises(ValueError, match=rf"names the TABULA code '{GERMAN_SINGLE_FAMILY_HOME}', but the given row is that of 'IE.N.TH.04"):
        TabulaBuildingDerivation.derive_from_row(_config(), irish_row)


@pytest.mark.base
def test_the_facts_cannot_be_changed_and_equal_buildings_have_equal_facts() -> None:
    """Fails if a field of the facts holds something that can be changed: only what cannot has a hash."""
    facts = TabulaBuildingDerivation(_config()).tabula_facts
    assert len({facts, TabulaBuildingDerivation(_config()).tabula_facts}) == 1
    assert copy.deepcopy(facts) == facts


@pytest.mark.base
def test_a_class_given_as_the_enumeration_is_recorded_like_its_name() -> None:
    """Fails if ``HeatCapacityClass.HEAVY`` is recorded as another word than the name "heavy"."""
    by_member, by_name = (TabulaBuildingDerivation(_config(building_heat_capacity_class=each)) for each in (HeatCapacityClass.HEAVY, "heavy"))
    assert by_member.description == by_name.description and "heat capacity class heavy" in by_member.description.source
    assert by_member.tabula_facts.building_heat_capacity_class == "heavy"
    assert dict(by_member.tabula_facts.building_heat_capacity_class_f_a)["heavy"] == 3.0


@pytest.mark.base
def test_a_building_that_states_its_description_has_no_tabula_facts() -> None:
    """Fails if the choice between a stated description and a TABULA row goes wrong for either kind of building."""
    config = _config()
    description, facts = TabulaBuildingDerivation.description_and_facts_of(config)
    assert facts is not None and facts.description == description == TabulaBuildingDerivation(config).description
    assert TabulaBuildingDerivation.description_and_facts_of(config.record_view()) == (description, None)


@pytest.mark.base
@pytest.mark.parametrize("columns", [{"u_value_columns": ("U_Actual_Wall_1",)}, {"transmission_adjustment_columns": ("b_Transmission_Wall_1",)}])
def test_an_element_whose_columns_do_not_belong_together_is_refused(columns: Dict[str, Any]) -> None:
    """Fails if a descriptor may pair three areas with one U-value or one adjustment factor."""
    with pytest.raises(ValueError, match="element 'wall' has 3 area columns"):
        dataclasses.replace(TabulaBuildingDerivation.WALL_ELEMENT, **columns)


@pytest.mark.base
def test_every_element_names_fields_of_the_configuration() -> None:
    """Fails if an element is overridden by a field the configuration does not have, or two elements by the same one."""
    derivation = TabulaBuildingDerivation
    elements = (derivation.FLOOR_ELEMENT, derivation.WALL_ELEMENT, derivation.ROOF_ELEMENT, derivation.WINDOW_ELEMENT, derivation.DOOR_ELEMENT)
    named = {name for element in elements for name in (element.configured_area_field, element.configured_u_value_field)}
    assert len(named) == 10 and named <= set(derivation.OVERRIDE_FIELDS)


@pytest.mark.base
@pytest.mark.parametrize(
    ("wall_columns", "configured_area_in_m2", "factor"),
    [({}, None, 2.0), ({}, 299.8, 2.0), ({"A_Wall_1": 0.0, "A_Wall_2": 0.0}, 100.0, 0.0)],
    ids=["scaled with the floor area", "configured", "no wall in the row"],
)
def test_the_sub_areas_of_the_walls_add_up_to_the_wall(wall_columns: Dict[str, float], configured_area_in_m2: object, factor: float) -> None:
    """Fails if the walls that get sun have another area than the walls that lose heat. The row has 141.2 + 8.7 = 149.9 m² of wall."""
    row = TabulaBuildingDerivation.lookup_row(GERMAN_SINGLE_FAMILY_HOME).assign(**wall_columns)
    config = _config(absolute_conditioned_floor_area_in_m2=242.4, facade_area_in_m2=configured_area_in_m2)
    assert TabulaBuildingDerivation.derive_areas(config, row).facade_scaling_factor == pytest.approx(factor)

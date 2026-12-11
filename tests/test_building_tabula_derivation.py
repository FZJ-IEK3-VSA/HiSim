"""The TABULA building derivation and the model parameters computed from its description.

The derivation turns a configuration naming a TABULA code into a building description whose source names the code, the
heat capacity class and every override that acted. ``BuildingInformation`` computes the model parameters from that
description alone, and the ``Building`` takes its window geometries from it.
"""

import dataclasses
from typing import Any

import pytest

from hisim.components.building import Building, BuildingConfig, BuildingDescription, BuildingInformation, WindowDescription
from hisim.components.building.solar_gains import WindowGeometry
from tests.test_building_one_day_snapshot import OneDaySnapshot

#: The default German single-family home, 121.2 m² in its TABULA row.
GERMAN_SINGLE_FAMILY_HOME = "DE.N.SFH.05.Gen.ReEx.001.002"
#: The default home's windows as ``Building.get_windows`` assembled them before it took them from the description:
#: south, east, north, west at 90°, horizontal at 0° without azimuth, the row's areas and the row's optics
#: ``F_f``, ``g_gl_n``, ``F_w`` and ``F_sh_vert``. These seven numbers per window are the solar-gains cache key.
DEFAULT_HOME_WINDOW_GEOMETRIES = (
    WindowGeometry(90.0, 180.0, 6.3, 0.3, 0.6, 0.9, 0.6),
    WindowGeometry(90.0, 90.0, 5.7, 0.3, 0.6, 0.9, 0.6),
    WindowGeometry(90.0, 0.0, 4.1, 0.3, 0.6, 0.9, 0.6),
    WindowGeometry(90.0, 270.0, 8.9, 0.3, 0.6, 0.9, 0.6),
    WindowGeometry(0.0, None, 0.0, 0.3, 0.6, 0.9, 0.6),
)


def _config(building_code: str = GERMAN_SINGLE_FAMILY_HOME, **overrides: Any) -> BuildingConfig:
    """Return the configuration of a TABULA building with the design outside temperature set, plus overrides."""
    config = BuildingConfig.for_tabula_code("Building", building_code=building_code)
    config.heating_reference_temperature_in_celsius = -7.0
    return dataclasses.replace(config, **overrides)


@pytest.mark.base
def test_from_tabula_is_the_description_the_model_parameters_use() -> None:
    """Fails if ``BuildingDescription.from_tabula`` and ``BuildingInformation`` derive different descriptions."""
    config = _config()
    assert BuildingDescription.from_tabula(config) == BuildingInformation(config).description


@pytest.mark.base
def test_the_source_names_code_and_class_and_nothing_else_without_overrides() -> None:
    """Fails if the source of a plain TABULA building names an override that did not act."""
    assert BuildingDescription.from_tabula(_config()).source == f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class medium"


@pytest.mark.base
def test_the_source_names_every_override_that_acted_in_the_fixed_order() -> None:
    """Fails if an override is missing from the source, or the order depends on how the configuration was written."""
    config = _config(facade_u_value_in_watt_per_m2_per_kelvin=0.2, number_of_apartments=2, building_heat_capacity_class="heavy")
    assert BuildingDescription.from_tabula(config).source == (
        f"TABULA {GERMAN_SINGLE_FAMILY_HOME}, heat capacity class heavy, number_of_apartments = 2, "
        "facade_u_value_in_watt_per_m2_per_kelvin = 0.2"
    )


@pytest.mark.base
def test_a_derived_value_out_of_range_is_refused_with_the_code() -> None:
    """Fails if a negative area override reaches the model parameters, or its refusal does not name the TABULA code."""
    with pytest.raises(ValueError, match=rf"^TABULA building {GERMAN_SINGLE_FAMILY_HOME}: OpaqueElementDescription\.area_in_m2 must be >= 0"):
        BuildingDescription.from_tabula(_config(facade_area_in_m2=-1.0))


@pytest.mark.base
def test_the_default_home_has_five_solar_windows_from_its_row() -> None:
    """Fails if the solar windows of the default home differ from its TABULA row's directions, areas and optics."""
    optics = {
        "frame_area_fraction_reduction_factor": 0.3,
        "glass_solar_transmittance": 0.6,
        "nonperpendicular_reduction_factor": 0.9,
        "external_shading_vertical_reduction_factor": 0.6,
    }
    assert BuildingDescription.from_tabula(_config()).solar_windows == (
        WindowDescription(area_in_m2=6.3, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=180.0, **optics),
        WindowDescription(area_in_m2=5.7, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=90.0, **optics),
        WindowDescription(area_in_m2=4.1, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=0.0, **optics),
        WindowDescription(area_in_m2=8.9, tilt_angle_in_degrees=90.0, azimuth_angle_in_degrees=270.0, **optics),
        WindowDescription(area_in_m2=0.0, tilt_angle_in_degrees=0.0, azimuth_angle_in_degrees=None, **optics),
    )


@pytest.mark.base
def test_the_window_geometries_are_the_former_ones() -> None:
    """Fails if a geometry, and with it the solar-gains cache key, differs from what the Building assembled before."""
    assert BuildingInformation(_config()).window_geometries() == DEFAULT_HOME_WINDOW_GEOMETRIES


@pytest.mark.base
def test_the_building_takes_its_window_geometries_from_the_model_parameters() -> None:
    """Fails if the ``Building`` assembles its windows anywhere else than from the description."""
    building = Building(
        config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME),
        my_simulation_parameters=OneDaySnapshot.simulation_parameters(),
    )
    assert building.window_geometries is building.my_building_information.window_geometries()
    assert building.window_geometries == DEFAULT_HOME_WINDOW_GEOMETRIES
    assert building.total_scaled_windows_area == 25.0


@pytest.mark.base
@pytest.mark.parametrize("floor_area_in_m2", [None, 250.0])
def test_the_ventilation_conductance_is_air_heat_capacity_times_air_changes_times_volume(floor_area_in_m2: object) -> None:
    """Fails if V is not the room height times the floor area, or H_ve = 0.34 Wh/(m³K) · (n_use + n_inf) · V changes order."""
    information = BuildingInformation(_config(absolute_conditioned_floor_area_in_m2=floor_area_in_m2))
    row = information.buildingdata_ref
    description = information.description
    assert description.conditioned_air_volume_in_m3 == float(row["h_room"].values[0]) * description.conditioned_floor_area_in_m2
    assert information.heat_conductance_ventilation_in_watt_per_kelvin == 0.34 * (
        float(row["n_air_use"].values[0]) + float(row["n_air_infiltration"].values[0])
    ) * description.conditioned_air_volume_in_m3

"""Test for scalability in building module.

The aim is to make the building module scalable via a factor which is the absolute conditioned floor area (or total base area)
divided by the conditioned floor area given by TABULA.
The window areas are scaled via the ratio of window area to wall area.
"""
import numpy as np
import pytest
from hisim import component
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import building
from hisim.config import SizingContext
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim import utils
from tests import functions_for_testing as fft


@pytest.mark.buildingtest
@utils.measure_execution_time
def test_building_scalability() -> None:
    """Verify building envelope surfaces scale linearly with conditioned floor area.

    Constructs a default German single-family home with occupancy (LPG connector)
    and Aachen weather, simulates one timestep at a baseline conditioned floor area of
    121.2 m², then re-runs the building for scaling factors 1, 5, and 12. Asserts that:
      - opaque envelope surfaces (facade, roof, floor) scale by the factor, and
      - window/door surfaces and per-orientation window areas scale consistently
        with the building's `window_scaling_factor`.
    """

    # Sets inputs
    absolute_conditioned_floor_area_in_m2 = 121.2
    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.full_year(
        year=2021, seconds_per_timestep=seconds_per_timestep
    )

    repo = component.SimRepository()

    # # in case ou want to check on all TABULA buildings -> run test over all building_codes
    # d_f = pd.read_csv(
    #     utils.HISIMPATH["housing"],
    #     decimal=",",
    #     sep=";",
    #     encoding="cp1252",
    #     low_memory=False,
    # )

    # for building_code in d_f["Code_BuildingVariant"]:
    #     if isinstance(building_code, str):
    # Set Residence
    # The weather config comes first because the building config copies its identity (weather_identity);
    # the weather component itself is added further down, as before.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")

    my_residence_config = (
        building.BuildingConfig.preset_german_single_family_home("Building")
    )
    my_residence_config.absolute_conditioned_floor_area_in_m2 = (
        absolute_conditioned_floor_area_in_m2
    )
    my_residence_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's (D-21).
    my_residence_config.heating_reference_temperature_in_celsius = (
        my_weather_config.heating_reference_temperature_in_celsius
    )
    # The technical room's location follows from the TABULA row; resolving sizes it, the only field left AUTO.
    my_residence_config = my_residence_config.resolve(SizingContext())
    my_residence = building.Building(
        config=my_residence_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_residence.set_sim_repo(repo)
    my_residence.i_prepare_simulation()

    log.information(my_residence_config.building_code)

    # Set Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )
    my_occupancy.set_sim_repo(repo)
    fft.prepare_components(my_occupancy)
    my_occupancy.i_prepare_simulation()

    # Set Weather
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_simulation_parameters
    )
    my_weather.set_sim_repo(repo)
    my_weather.i_prepare_simulation()

    number_of_outputs = fft.get_number_of_outputs(
        [my_occupancy, my_weather, my_residence]
    )
    stsv: component.SingleTimeStepValues = component.SingleTimeStepValues(
        number_of_outputs
    )
    my_residence.temperature_outside_channel.source_output = (
        my_weather.air_temperature_output
    )
    my_residence.altitude_channel.source_output = my_weather.altitude_output
    my_residence.azimuth_channel.source_output = my_weather.azimuth_output
    my_residence.direct_normal_irradiance_channel.source_output = my_weather.dni_output
    my_residence.direct_horizontal_irradiance_channel.source_output = (
        my_weather.dhi_output
    )
    my_residence.occupancy_heat_gain_channel.source_output = (
        my_occupancy.heating_by_residents_channel
    )

    fft.add_global_index_of_components([my_occupancy, my_weather, my_residence])

    log.information(f"Seconds per Timestep: {seconds_per_timestep}")
    log.information(
        f"Absolute conditioned floor area without scaling {absolute_conditioned_floor_area_in_m2}\n"
    )

    my_residence.seconds_per_timestep = seconds_per_timestep

    # Simulates
    my_occupancy.i_simulate(0, stsv, False)
    my_weather.i_simulate(0, stsv, False)
    my_residence.i_simulate(0, stsv, False)

    # some variables to test
    opaque_surfaces_without_scaling = [my_residence.my_building_information.facade_area_in_m2,
                                       my_residence.my_building_information.roof_area_in_m2,
                                       my_residence.my_building_information.floor_area_in_m2]

    window_and_door_surfaces_without_scaling = [my_residence.my_building_information.window_area_in_m2,
                                                my_residence.my_building_information.door_area_in_m2]

    window_areas_without_scaling = my_residence.my_building_information.scaled_window_areas_in_m2

    log.information(f"{window_areas_without_scaling}")

    # check building test with different absolute conditioned floor areas
    scaling_factors = [1, 5, 12]
    for factor in scaling_factors:
        absolute_conditioned_floor_area_in_m2_scaled = (
            factor * absolute_conditioned_floor_area_in_m2
        )
        log.information(
            f"Absolute conditioned floor area {factor} times upscaled: {absolute_conditioned_floor_area_in_m2_scaled}"
        )
        my_residence_config.absolute_conditioned_floor_area_in_m2 = (
            absolute_conditioned_floor_area_in_m2_scaled
        )
        my_residence_config.weather_identity = my_weather_config.identity()
        my_residence_config.heating_reference_temperature_in_celsius = (
            my_weather_config.heating_reference_temperature_in_celsius
        )
        my_residence_config = my_residence_config.resolve(SizingContext())
        my_residence = building.Building(
            config=my_residence_config,
            my_simulation_parameters=my_simulation_parameters,
        )
        my_residence.set_sim_repo(repo)
        my_residence.i_prepare_simulation()
        my_residence.i_simulate(0, stsv, False)

        opaque_surfaces_with_scaling = [my_residence.my_building_information.facade_area_in_m2,
                                       my_residence.my_building_information.roof_area_in_m2,
                                       my_residence.my_building_information.floor_area_in_m2]

        window_and_door_surfaces_with_scaling = [my_residence.my_building_information.window_area_in_m2,
                                                my_residence.my_building_information.door_area_in_m2,]

        # scaled_window_area = window_area / total_wall_area * scaled_total_wall_area
        # = window_area / (4 * sqrt(conditioned_floor_area) * room_height) * 4 * sqrt(scaled_conditioned_floor_area) * room_height
        # = window_area * sqrt(scaled_conditioned_floor_area / conditioned_floor_area)
        scaling_factor_for_window_areas = my_residence.my_building_information.window_scaling_factor

        window_areas_with_scaling = [
            x * scaling_factor_for_window_areas for x in window_areas_without_scaling
        ]
        log.information(
            f"Opaque surface areas {factor} times upscaled: {opaque_surfaces_with_scaling}\n"
        )
        log.information(
            f"window areas {factor} times upscaled: {window_areas_with_scaling}\n"
        )

        # test if opaque envelope surface areas of building scale with conditioned floor area
        np.testing.assert_allclose(
            [x * factor for x in opaque_surfaces_without_scaling],
            opaque_surfaces_with_scaling,
            rtol=0.01,
        )

        # test if window and door envelope surface areas of building scale with conditioned floor area
        np.testing.assert_allclose(
            [x * factor for x in window_and_door_surfaces_without_scaling],
            window_and_door_surfaces_with_scaling,
            rtol=0.01,
        )

        # test if window areas of building scale with conditioned floor area
        np.testing.assert_allclose(
            my_residence.my_building_information.scaled_window_areas_in_m2,
            window_areas_with_scaling,
            rtol=0.01,
        )

"""Test for building module."""

import datetime
import time
import pytest

from hisim import component
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import building
from hisim.config import SizingContext
from hisim.loadtypes import LoadTypes, Units
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim import utils
from hisim.config import ComponentID
from tests import functions_for_testing as fft


# Builds a LoadProfileGenerator occupancy connector and a full year of weather before it
# simulates, so it is a full-simulation test, not a unit-scale one; see pytest.ini.
@pytest.mark.extendedbase
@utils.measure_execution_time
def test_building() -> None:
    """Verify the building thermal model cools at a bounded rate without heating.

    Sets up a default German single-family-home `Building` wired to a `Weather`
    instance (Aachen), a UTSP LPG occupancy connector, and a fake thermal
    delivery output. Runs a single time step at t=0 for several resolutions
    (60 s, 15 min, 1 h) and asserts that the simulated thermal-mass
    temperature does not fall more than ~0.1 °C per minute below the
    building config's initial internal temperature.
    """

    log.profile(f"Test Building start @ {datetime.datetime.now():%d-%b-%Y %H:%M:%S}")

    t_one = time.perf_counter()

    seconds_per_timestep = 60
    my_simulation_parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)

    repo = component.SimRepository()

    t_two = time.perf_counter()
    log.profile(f"T1: {t_two - t_one}")

    # # check on all TABULA buildings -> run test over all building_codes
    # d_f = pd.read_csv(
    #     utils.HISIMPATH["housing"],
    #     decimal=",",
    #     sep=";",
    #     encoding="cp1252",
    #     low_memory=False,
    # )

    # for building_code in d_f["Code_BuildingVariant"]:
    #     if isinstance(building_code, str):
    #         my_residence_config.building_code = building_code

    #         my_residence = building.Building(
    #             config=my_residence_config, my_simulation_parameters=my_simulation_parameters)
    #         log.information(building_code)

    t_three = time.perf_counter()
    log.profile(f"T2:{t_three - t_two}")

    # Set Weather
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)
    my_weather.set_sim_repo(repo)
    my_weather.i_prepare_simulation()
    t_four = time.perf_counter()
    log.profile(f"T3: {t_four - t_three}")

    # Set Residence
    my_residence_config = building.BuildingConfig.preset_german_single_family_home("Building")

    my_residence_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field (D-21), so it is resolved before the component is built.
    my_residence_config = my_residence_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_residence = building.Building(
        config=my_residence_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_residence.set_sim_repo(repo)
    my_residence.i_prepare_simulation()

    # Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )
    my_occupancy.set_sim_repo(repo)
    my_occupancy.i_prepare_simulation()
    # Fake power delivered
    thermal_power_delivered_output = component.ComponentOutput(
        "FakeThermalDeliveryMachine",
        "ThermalDelivery",
        LoadTypes.HEATING,
        Units.WATT,
        component_id=ComponentID("FakeThermalDeliveryMachine"),
    )
    t_five = time.perf_counter()
    log.profile(f"T4: {t_four - t_five}")

    number_of_outputs = fft.get_number_of_outputs(
        [my_occupancy, my_weather, my_residence, thermal_power_delivered_output]
    )
    stsv: component.SingleTimeStepValues = component.SingleTimeStepValues(number_of_outputs)
    my_residence.temperature_outside_channel.source_output = my_weather.air_temperature_output
    my_residence.altitude_channel.source_output = my_weather.altitude_output
    my_residence.azimuth_channel.source_output = my_weather.azimuth_output
    my_residence.direct_normal_irradiance_channel.source_output = my_weather.dni_output
    my_residence.direct_horizontal_irradiance_channel.source_output = my_weather.dhi_output
    my_residence.occupancy_heat_gain_channel.source_output = my_occupancy.heating_by_residents_channel
    my_residence.thermal_power_delivered_channel.source_output = thermal_power_delivered_output

    fft.add_global_index_of_components([my_occupancy, my_weather, my_residence, thermal_power_delivered_output])

    # Test building models for various time resolutions
    #   -> assume weather and occupancy data from t=0 (time resolution 1 min)
    #   -> calculate temperature of building ( with no heating considered) for varios time steps
    #   -> check if temperature difference is proportional to time step size ( > 0.1 °C per minute)
    t_six = time.perf_counter()
    log.profile(f"T5: {t_six - t_five}")

    for seconds_per_timestep in [60, 60 * 15, 60 * 60]:

        log.trace(f"Seconds per Timestep: {seconds_per_timestep}")
        log.information(f"Seconds per Timestep: {seconds_per_timestep}")

        my_residence.seconds_per_timestep = seconds_per_timestep

        # Simulates
        stsv.values[my_residence.thermal_mass_temperature_channel.global_index] = 23

        my_occupancy.i_simulate(0, stsv, False)
        my_weather.i_simulate(0, stsv, False)
        my_residence.i_simulate(0, stsv, False)

        log.information(f"Fake Residence Thermal Power Delivery Output: {stsv.values[0]}")
        log.information(f"Occupancy Outputs: {stsv.values[1:5]}")
        log.information(f"Weather Outputs: {stsv.values[5:14]}")
        log.information(f"Residence Outputs: {stsv.values[14:18]}\n")

        assert (
            stsv.values[my_residence.thermal_mass_temperature_channel.global_index]
            - my_residence_config.initial_internal_temperature_in_celsius
        ) > -0.1 * (seconds_per_timestep / 60)

    t_seven = time.perf_counter()
    log.profile(f"T6: {t_seven - t_six}")
    log.profile(f"Finished @ {datetime.datetime.now():%d-%b-%Y %H:%M:%S}")


@pytest.mark.base
def test_mutating_seconds_per_timestep_refreshes_crank_nicolson_factors() -> None:
    """Reassigning ``seconds_per_timestep`` after construction updates the Crank-Nicolson step factors."""
    params_60s = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    params_3600s = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    weather_config = weather.WeatherConfig.preset_aachen("Weather")
    config = building.BuildingConfig.preset_german_single_family_home("Building")
    config.weather_identity = weather_config.identity()
    config = config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=weather_config.heating_reference_temperature_in_celsius
        )
    )
    mutated = building.Building(config=config, my_simulation_parameters=params_60s)
    fresh = building.Building(config=config, my_simulation_parameters=params_3600s)

    mutated.seconds_per_timestep = 3600

    assert mutated.calc_next_thermal_mass_temperature_in_celsius(20.0, 5000.0) == (
        fresh.calc_next_thermal_mass_temperature_in_celsius(20.0, 5000.0)
    )

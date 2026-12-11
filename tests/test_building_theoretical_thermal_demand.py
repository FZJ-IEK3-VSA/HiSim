"""Test for heat demand calculation in the building module."""

import shutil
from pathlib import Path
from typing import Optional, Tuple
import numpy as np
import pytest

import hisim.simulator as sim
from hisim.simulator import SimulationParameters
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import building
from hisim.components import idealized_electric_heater
from hisim.components import electricity_meter
from hisim.config import ComponentID, SizingContext
from hisim.setup_rules.kinds import SetupKind
from tests.testing_utils import TestingUtils
from tests.heating_season_rig import heating_season_into
from tests.idealized_heater_rig import controller_between, heat_into


__authors__ = "Katharina Rieck, Noah Pflugradt"
__copyright__ = "Copyright 2022, FZJ-IEK-3"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

# SYSTEM_SETUP_SCRIPT_PATH and FUNC needed to build simulator, SYSTEM_SETUP_SCRIPT_PATH is fake
SYSTEM_SETUP_SCRIPT_PATH: str = "../system_setups/household_for_test_building_theoretical_heat_demand.py"


def _build_components(
    my_simulation_parameters: SimulationParameters,
) -> Tuple[
    "weather.Weather",
    "idealized_electric_heater.IdealizedElectricHeater",
    "building.Building",
    "loadprofilegenerator_utsp_connector.UtspLpgConnector",
    "idealized_electric_heater.IdealizedHeaterControllerConfig",
]:
    """Build the weather, idealized heater, building, and occupancy components.

    The heater is configured with a narrow heating/cooling band so that it supplies
    exactly the building's theoretical thermal demand.
    """
    # Set Fake Heater set temperatures
    set_heating_temperature_in_celsius = 20
    set_cooling_temperature_in_celsius = 22

    # Build Weather
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_simulation_parameters
    )
    # Build Fake Heater Config
    my_idealized_heater_controller_config = idealized_electric_heater.IdealizedHeaterControllerConfig(
        component_id=ComponentID(name="IdealizedHeaterController"),
        set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
    )
    my_idealized_electric_heater_config = idealized_electric_heater.IdealizedHeaterConfig.preset_standard(
        "IdealizedElectricHeater"
    )
    # Build Fake Heater
    my_idealized_electric_heater = idealized_electric_heater.IdealizedElectricHeater(
        my_simulation_parameters=my_simulation_parameters,
        config=my_idealized_electric_heater_config,
    )

    # Build Building
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")

    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field (D-21), so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_building = building.Building(
        config=my_building_config, my_simulation_parameters=my_simulation_parameters
    )

    # Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    return (
        my_weather,
        my_idealized_electric_heater,
        my_building,
        my_occupancy,
        my_idealized_heater_controller_config,
    )


def _connect_components(
    my_weather: weather.Weather,
    my_idealized_electric_heater: idealized_electric_heater.IdealizedElectricHeater,
    my_building: building.Building,
    my_occupancy: loadprofilegenerator_utsp_connector.UtspLpgConnector,
) -> None:
    """Wire the building's inputs to weather, occupancy, and the heater.

    The building consumes irradiance/temperature from the weather, internal gains
    from occupancy, and the delivered thermal power from the idealized heater. The
    heater in turn reads the building's theoretical thermal demand.
    """
    # Building
    my_building.connect_input(
        my_building.Altitude, my_weather.component_name, my_weather.Altitude
    )
    my_building.connect_input(
        my_building.Azimuth, my_weather.component_name, my_weather.Azimuth
    )
    my_building.connect_input(
        my_building.DirectNormalIrradiance,
        my_weather.component_name,
        my_weather.DirectNormalIrradiance,
    )
    my_building.connect_input(
        my_building.DiffuseHorizontalIrradiance,
        my_weather.component_name,
        my_weather.DiffuseHorizontalIrradiance,
    )
    my_building.connect_input(
        my_building.GlobalHorizontalIrradiance,
        my_weather.component_name,
        my_weather.GlobalHorizontalIrradiance,
    )
    my_building.connect_input(
        my_building.DirectNormalIrradianceExtra,
        my_weather.component_name,
        my_weather.DirectNormalIrradianceExtra,
    )
    my_building.connect_input(
        my_building.ApparentZenith, my_weather.component_name, my_weather.ApparentZenith
    )
    my_building.connect_input(
        my_building.TemperatureOutside,
        my_weather.component_name,
        my_weather.TemperatureOutside,
    )
    my_building.connect_input(
        my_building.HeatingByResidents,
        my_occupancy.component_name,
        my_occupancy.HeatingByResidents,
    )
    my_building.connect_input(
        my_building.HeatingByDevices,
        my_occupancy.component_name,
        my_occupancy.HeatingByDevices,
    )
    heat_into(my_building, my_idealized_electric_heater)


def _assert_indoor_temperature(
    my_sim: sim.Simulator, my_building: building.Building
) -> None:
    """Assert the indoor air temperature stays within the building's set temperatures."""
    building_indoor_air_temperatures = my_sim.results_data_frame[
        "Building - TemperatureIndoorAir [Temperature - °C]"
    ]

    for air_temperature in building_indoor_air_temperatures.values:
        # check if air temperature in building is held between set temperatures
        assert (
            my_building.set_heating_temperature_in_celsius
            <= np.round(air_temperature)
            <= my_building.set_cooling_temperature_in_celsius
        )


@pytest.mark.buildingtest
def test_house_with_idealized_electric_heater_for_heating_test(
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:
    """Test that an idealized electric heater holds indoor temperature within setpoints.

    Builds a one-week household simulation (weather, occupancy, building, and an
    idealized electric heater that supplies exactly the building's theoretical
    thermal demand) and asserts that the resulting indoor air temperature stays
    between the configured heating and cooling set temperatures at every timestep.

    Args:
        my_simulation_parameters: Optional pre-built simulation parameters. If
            `None`, a one-week simulation for 2021 with hourly timesteps is
            constructed and used.
    """

    # =========================================================================================================================================================
    # Simulation Parameters

    # Set Simulation Parameters
    year = 2021
    seconds_per_timestep = 60 * 60

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.one_week_only(
            year=year, seconds_per_timestep=seconds_per_timestep
        )
    my_simulation_parameters.result_directory = TestingUtils.get_result_directory()
    shutil.rmtree(my_simulation_parameters.result_directory, ignore_errors=True)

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
    #         log.information("building code " + str(building_code))

    # this part is copied from hisim_main
    # Build Simulator
    system_setup_directory = str(Path(SYSTEM_SETUP_SCRIPT_PATH).resolve().parent)

    my_sim: sim.Simulator = sim.Simulator(
        module_directory=system_setup_directory,
        my_simulation_parameters=my_simulation_parameters,
        module_filename="household_for_test_building_theoretical_heat_demand",
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # =========================================================================================================================================================
    # Build, connect, run, and assert

    (
        my_weather,
        my_idealized_electric_heater,
        my_building,
        my_occupancy,
        my_idealized_heater_controller_config,
    ) = _build_components(my_simulation_parameters)
    _connect_components(
        my_weather, my_idealized_electric_heater, my_building, my_occupancy
    )

    # Add Components to Simulator and run all timesteps
    my_sim.add_component(my_weather)
    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_building)
    # The building reads its heating season from a heating curve, which only serves that here.
    my_sim.add_component(
        heating_season_into(
            my_building,
            my_weather,
            my_idealized_heater_controller_config.set_heating_temperature_in_celsius,
        )
    )
    my_sim.add_component(controller_between(my_building, my_idealized_electric_heater, my_idealized_heater_controller_config))
    my_sim.add_component(my_idealized_electric_heater)
    # The electricity of the occupancy and the heater passes a meter: with the weather exempt, no component of this
    # run is undeclared, so the energy balance fails an electricity port no meter reads (owner decision Q-H).
    my_sim.add_component(
        electricity_meter.ElectricityMeter(
            my_simulation_parameters=my_simulation_parameters,
            config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
        ),
        connect_automatically=True,
    )

    my_sim.run_all_timesteps()

    _assert_indoor_temperature(my_sim, my_building)

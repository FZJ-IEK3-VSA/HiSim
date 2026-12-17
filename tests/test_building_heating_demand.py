"""Test for heat demand calculation in the building module.

The aim is to compare the calculated heat demand in the building module with the heat demand given by TABULA.
"""
from pathlib import Path
from typing import Optional
import pytest

import numpy as np

import hisim.simulator as sim
from hisim.simulator import SimulationParameters
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import building
from hisim.components import idealized_electric_heater
from hisim.components import room_thermostat
from hisim.components import electricity_meter
from hisim import log
from hisim import utils
from hisim.config import ComponentID, SizingContext
from hisim.setup_rules.kinds import SetupKind
from tests.heating_season_rig import room_thermostat_into
from tests.idealized_heater_rig import controller_between, heat_into

__authors__ = "Vitor Hugo Bellotto Zago, Noah Pflugradt"
__copyright__ = "Copyright 2022, FZJ-IEK-3"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

# PATH and FUNC needed to build simulator, PATH is fake
PATH: str = "../system_setups/household_for_test_building_heat_demand.py"


@pytest.mark.xfail(
    reason="Heating by devices was integrated in the internal heat gains, so the "
    "calculated heating demand no longer matches the TABULA reference within 10 %. "
    "See issue #637 - a human must confirm whether to fix the production code or "
    "widen the tolerance.",
    strict=False,
)
@pytest.mark.buildingtest
@utils.measure_execution_time
def test_house_with_idealized_electric_heater_for_testing_heating_demand(
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:  # noqa: too-many-statements
    """Test annual heating energy demand against TABULA reference values.

    Builds a household simulation with occupancy (LPG UTSP connector), weather
    (Aachen), a German single-family-home building, and an idealized electric
    heater, then runs a full year and compares the calculated floor-area-
    normalised heating demand against the TABULA reference value with a 10 %
    relative tolerance.

    Currently marked ``xfail`` because heating-by-devices was integrated into
    internal heat gains, causing the calculated demand to diverge from the
    TABULA reference (see issue #637).

    Args:
        my_simulation_parameters: Optional pre-built simulation parameters.
            If ``None``, a full-year simulation for 2021 with hourly
            (3600 s) timesteps is constructed automatically.
    """

    # =========================================================================================================================================================
    # System Parameters

    # Set Simulation Parameters
    year = 2021
    seconds_per_timestep = 60 * 60

    # Set Fake Heater
    set_heating_temperature_for_building_in_celsius = 19.5
    set_cooling_temperature_for_building_in_celsius = 20.5

    # =========================================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.full_year(year=year, seconds_per_timestep=seconds_per_timestep)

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
    path_to_be_added = str(Path(PATH).resolve().parent)

    my_sim: sim.Simulator = sim.Simulator(
        module_directory=path_to_be_added,
        my_simulation_parameters=my_simulation_parameters,
        module_filename="household_for_test_building_heat_demand",
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # Build Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")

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
    my_building = building.Building(config=my_building_config, my_simulation_parameters=my_simulation_parameters)
    # Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # Build Weather
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)
    # Build Fake Heater Config
    my_idealized_electric_heater_config = idealized_electric_heater.IdealizedHeaterConfig(
        component_id=ComponentID(name="IdealizedElectricHeater"),
    )
    # Build Fake Heater
    my_idealized_electric_heater = idealized_electric_heater.IdealizedElectricHeater(
        my_simulation_parameters=my_simulation_parameters,
        config=my_idealized_electric_heater_config,
    )
    # =========================================================================================================================================================
    # Connect Components

    # Building
    my_building.connect_input(my_building.Altitude, my_weather.component_name, my_weather.Altitude)
    my_building.connect_input(my_building.Azimuth, my_weather.component_name, my_weather.Azimuth)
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
    my_building.connect_input(my_building.ApparentZenith, my_weather.component_name, my_weather.ApparentZenith)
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
    # The room thermostat owns the band the building holds: 19.5 °C heating, 20.5 °C cooling.
    my_room_thermostat = room_thermostat_into(
        my_building,
        room_thermostat.RoomThermostatConfig(
            component_id=ComponentID(name="RoomThermostat"),
            set_heating_temperature_in_celsius=set_heating_temperature_for_building_in_celsius,
            set_cooling_temperature_in_celsius=set_cooling_temperature_for_building_in_celsius,
        ),
    )

    # =========================================================================================================================================================
    # Add Components to Simulator and run all timesteps

    my_sim.add_component(my_weather)
    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_building)
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(controller_between(my_building, my_idealized_electric_heater))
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

    # =========================================================================================================================================================
    # Calculate annual heat pump heating energy

    results_heating = my_sim.results_data_frame["IdealizedElectricHeater - HeatingPowerDelivered [Heating - W]"]

    sum_heating_in_watt_timestep = sum(results_heating)
    log.information(f"sum heating [W*timestep] {sum_heating_in_watt_timestep}")
    timestep_factor = seconds_per_timestep / 3600
    sum_heating_in_watt_hour = sum_heating_in_watt_timestep * timestep_factor
    sum_heating_in_kilowatt_hour = sum_heating_in_watt_hour / 1000
    # =========================================================================================================================================================
    # Test annual floor related heating demand

    energy_need_for_heating_given_by_tabula_in_kilowatt_hour_per_year_per_m2 = (
        my_building.my_building_information.reference_heating_demand_per_m2
    )

    assert my_building_config.absolute_conditioned_floor_area_in_m2 is not None
    energy_need_for_heating_from_idealized_electric_heater_in_kilowatt_hour_per_year_per_m2 = (
        sum_heating_in_kilowatt_hour / my_building_config.absolute_conditioned_floor_area_in_m2
    )
    deviation_of_both_values_in_percent = round(
        energy_need_for_heating_from_idealized_electric_heater_in_kilowatt_hour_per_year_per_m2
        / energy_need_for_heating_given_by_tabula_in_kilowatt_hour_per_year_per_m2
        * 100
    )
    log.information(
        f"energy need for heating from tabula [kWh/(a*m2)] {energy_need_for_heating_given_by_tabula_in_kilowatt_hour_per_year_per_m2}"
    )
    log.information(
        f"energy need for heating from idealized electric heater [kWh/(a*m2)] {energy_need_for_heating_from_idealized_electric_heater_in_kilowatt_hour_per_year_per_m2}"
    )
    log.information(f"Deviation of both values {deviation_of_both_values_in_percent} %")

    # The comparison below currently diverges from the TABULA reference because heating by
    # devices was integrated in the internal heat gains. See issue #637: a human must confirm
    # whether the production code should be fixed or the tolerance widened. The test is marked
    # xfail so it keeps exercising this assertion without breaking CI while this is unresolved.
    log.information(
        """This test fails now because heating by devices was integrated in internal heat gains.
TODO: Find out why heating demands are so different. Compare annual solar and internal gains as well as
heat transfer through transmission and ventilation with TABULA reference values.
See TABULA calculation method here: https://www.iwu.de/fileadmin/publikationen/gebaeudebestand/episcope/2013_IWU_LogaEtDiefenbach_TABULA-Calculation-Method.pdf"""
    )

    # test whether tabula energy demand for heating is equal to energy demand for heating generated from idealized electric heater with a tolerance of 10%
    np.testing.assert_allclose(
        energy_need_for_heating_given_by_tabula_in_kilowatt_hour_per_year_per_m2,
        energy_need_for_heating_from_idealized_electric_heater_in_kilowatt_hour_per_year_per_m2,
        rtol=0.10,
    )

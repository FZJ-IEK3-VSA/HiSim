"""Air-conditioned household."""

from typing import Optional

import pandas as pd

from hisim import utils
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulator import SimulationParameters
from hisim.simulator import Simulator
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import generic_pv_system
from hisim.components import building
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import air_conditioner
from hisim.components import electricity_meter
from hisim import loadtypes
from hisim.config import ComponentID, SizingContext, concrete
from hisim.setup_rules.kinds import SetupKind


__authors__ = "Marwa Alfouly, Sebastian Dickler, Kristina Dabrock"
__copyright__ = "Copyright 2025, HiSim - Household Infrastructure and Building Simulator"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Kristina Dabrock"
__email__ = "k.dabrock@fz-juelich.de"
__status__ = "development"


def setup_function(
    my_sim: Simulator,
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:
    """Household Model.

    This setup function emulates an air-conditioned house.
    Here the residents have their electricity covered by a photovoltaic system and the electric grid.
    Thermal load of the building is covered with an air conditioner.

    Connected components are:
        - Occupancy (Residents' Demands)
        - Weather
        - Photovoltaic System
        - Building
        - Heating curve (heating season for the building and the air conditioner controller)
        - Air conditioner and controller
        - Electricity meter

    Analyzed region: Southern Europe.

    Representative locations selected according to climate zone with
    focus on the Mediterranean climate as it has the highest cooling demand.

    TABULA code for the exemplary single-family household is chosen according to the construction year class:

        1. Seville: ES.ME.SFH.05.Gen.ReEx.001.001 , construction year: 1980 - 2006 okay
        2. Madrid:  ES.ME.SFH.05.Gen.ReEx.001.001 , construction year: 1980 - 2006 okay
        3. Milan: IT.MidClim.SFH.06.Gen.ReEx.001.001 , construction year: 1976 - 1990 okay
        4. Belgrade: RS.N.SFH.06.Gen.ReEx.001.002, construction year: 1981-1990 okay
        5. Ljubljana: SI.N.SFH.04.Gen.ReEx.001.003, construction year: 1981-2001   okay

        For the following two locations building were selected for a different construction class, because at earlier
        years the building are of old generation (compared to the other 5 locations)

        6. Athens: GR.ZoneB.SFH.03.Gen.ReEx.001.001 , construction year: 2001 - 2010
        7. Cyprus: CY.N.SFH.03.Gen.ReEx.001.003, , construction year: 2007 - 2013

    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # Set general simulation parameters
    year = 2021
    seconds_per_timestep = 60

    # Build components

    """System parameters"""

    if my_simulation_parameters is None:
        # my_simulation_parameters = SimulationParameters.one_day_only_with_only_plots(year, seconds_per_timestep)
        my_simulation_parameters = SimulationParameters.full_year_with_only_plots(year, seconds_per_timestep)
        my_simulation_parameters.enable_plots_only()
        my_simulation_parameters.post_processing_options.extend([
            PostProcessingOptions.COMPUTE_KPIS,
            PostProcessingOptions.COMPUTE_CAPEX,
            PostProcessingOptions.COMPUTE_OPEX,
            PostProcessingOptions.GENERATE_PDF_REPORT,
        ])

    my_sim.set_simulation_parameters(my_simulation_parameters)

    """Building (1/2)"""
    heating_reference_temperatures = pd.read_csv(utils.HISIMPATH["housing_reference_temperatures"])
    heating_reference_temperature = heating_reference_temperatures.set_index("Location").loc[
        "ES", "HeatingReferenceTemperature"
    ]
    # The weather config is created first: the building config copies its identity (weather_identity)
    # and must have it before the building is built. The weather component is still added below.
    my_weather_config = weather.WeatherConfig.for_location(
        "Weather", weather.LocationEnum.SEVILLE, heating_reference_temperature
    )

    # The German reference house's preset with the Spanish archetype: the preset's sized fields (where the
    # technical room is, from the archetype's cellar code) stay AUTO, so the recorded twin re-sizes them.
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.building_code = "ES.ME.SFH.04.Gen.ReEx.001.003"
    my_building_config.absolute_conditioned_floor_area_in_m2 = None
    my_building_config.initial_internal_temperature_in_celsius = 22
    my_building_config.enable_opening_windows = False
    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field, so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_building = building.Building(
        config=my_building_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_building_model_parameters = building.BuildingModelParameters(config=my_building_config)

    """Room thermostat"""
    # The L2 controller that owns the room band: the building, the heating curve and the air conditioner's controller
    # read it. The house holds 20 °C while heating and 24 °C while cooling.
    my_room_thermostat_config = room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat")
    my_room_thermostat_config.set_heating_temperature_in_celsius = 20.0
    my_room_thermostat_config.set_cooling_temperature_in_celsius = 24.0
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters, config=my_room_thermostat_config
    )

    """ Occupancy Profile """
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")

    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_sim.add_component(my_occupancy)

    """Weather"""

    my_weather = weather.Weather(
        config=my_weather_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_sim.add_component(my_weather)

    """Heating curve"""
    # The heating curve serves only as the building's season source: the building's theoretical demand heats only in
    # the heating season and cools only outside it. Nothing reads its supply temperature, because the air conditioner
    # follows its own controller and the house has no water circuit, so the emitter type is pinned by the preset.
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=my_weather_config.heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat_config.set_heating_temperature_in_celsius,
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_heating_curve.connect_only_predefined_connections(my_weather, my_room_thermostat)
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(my_heating_curve)

    """Photovoltaic System"""
    pv_system_power_in_watt = 4e3
    pv_co2_footprint = pv_system_power_in_watt * 1e-3 * 130.7
    pv_cost = pv_system_power_in_watt * 1e-3 * 535.81
    my_photovoltaic_system_config = generic_pv_system.PVSystemConfig(
        time=year,
        location=my_weather_config.location,
        power_in_watt=pv_system_power_in_watt,
        load_module_data=False,
        module_name="Hanwha HSL60P6-PA-4-250T [2013]",
        integrate_inverter=True,
        module_database=generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
        inverter_database=generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE,
        tilt=30,
        azimuth=180,
        inverter_name="ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_",
        source_weight=-1,
        component_id=ComponentID(name="PVSystem"),
        device_co2_footprint_in_kg=pv_co2_footprint,
        investment_costs_in_euro=pv_cost,
        maintenance_costs_in_euro_per_year=0.01 * pv_cost,
        subsidy_as_percentage_of_investment_costs=0.0,
        lifetime_in_years=25,
        share_of_maximum_pv_potential=1.0,
        predictive_control=False,
        prediction_horizon=None,
    )
    my_photovoltaic_system_config.weather_identity = my_weather_config.identity()
    # The inverter stands in the building's technical room.
    my_photovoltaic_system_config = my_photovoltaic_system_config.resolve(
        SizingContext(technical_room_location=concrete(my_building_config.technical_room_location))
    )
    my_photovoltaic_system = generic_pv_system.PVSystem(
        config=my_photovoltaic_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_photovoltaic_system.connect_only_predefined_connections(my_weather)
    my_sim.add_component(my_photovoltaic_system)

    """Air Conditioner"""
    my_air_conditioner_config = air_conditioner.AirConditionerConfig.for_building_load(
        "AirConditioner",
        heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
        heating_reference_temperature_in_celsius=my_building_model_parameters.heating_reference_temperature_in_celsius,
    )
    my_air_conditioner = air_conditioner.AirConditioner(
        config=my_air_conditioner_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_sim.add_component(my_air_conditioner, connect_automatically=True)

    """Building (2/2)"""
    my_building.connect_only_predefined_connections(my_weather, my_occupancy)
    my_building.connect_input(
        my_building.HeatingSeason,
        my_heating_curve.component_name,
        my_heating_curve.HeatingSeason,
    )
    my_building.connect_input(
        my_building.ThermalPowerDelivered,
        my_air_conditioner.component_name,
        my_air_conditioner.ThermalPowerDelivered,
    )
    # the building books the two directions of that heat, each >= 0, on its input ports
    my_building.connect_input(
        my_building.HeatReceivedInWatt,
        my_air_conditioner.component_name,
        my_air_conditioner.HeatDeliveredInWatt,
    )
    my_building.connect_input(
        my_building.HeatRemovedByCoolingInWatt,
        my_air_conditioner.component_name,
        my_air_conditioner.HeatDrawnForCoolingInWatt,
    )
    my_sim.add_component(my_building, connect_automatically=True)

    """Air conditioner on-off controller"""
    my_air_conditioner_controller_config = air_conditioner.AirConditionerControllerConfig.preset_standard(
        "AirConditionerControllerConfig"
    )
    my_air_conditioner_controller = air_conditioner.AirConditionerController(
        config=my_air_conditioner_controller_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    my_sim.add_component(my_air_conditioner_controller, connect_automatically=True)

    """Electricity Meter"""
    # Every electricity-balance KPI is derived from a meter: without one, the grid exchange is unknown
    # and the self-sufficiency chain in kpi_preparation.py has nothing to work from.
    my_electricity_meter = electricity_meter.ElectricityMeter(
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
        my_simulation_parameters=my_simulation_parameters,
    )
    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_photovoltaic_system.component_name,
        source_component_output=my_photovoltaic_system.ElectricityOutput,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[
            loadtypes.ComponentType.PV,
            loadtypes.InandOutputType.ELECTRICITY_PRODUCTION,
        ],
        source_weight=999,
    )
    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_occupancy.component_name,
        source_component_output=my_occupancy.ElectricalPowerConsumption,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[loadtypes.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )
    # The air conditioner has no ComponentType of its own, so it is tagged only as uncontrolled
    # consumption -- which is what it is: nothing dispatches it but its own on-off controller.
    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_air_conditioner.component_name,
        source_component_output=my_air_conditioner.ElectricalPowerConsumption,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[loadtypes.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )
    my_sim.add_component(my_electricity_meter)

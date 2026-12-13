"""Tests for the simple air-conditioner household building-sizer system setup.

Covers four concerns:

1.  That a :class:`~hisim.components.building.Building` whose
    ``HeatingByResidents`` and ``HeatingByDevices`` inputs are left unconnected
    (no occupancy component) still simulates correctly with zero internal heat
    gains: the two inputs are optional.
2.  That :func:`setup_function` in
    ``system_setups/simple_air_conditioner_household_building_sizer.py`` builds
    the expected seven-component graph (Building, UTSPConnector, Weather,
    HeatingCurveController, SimpleAirConditioner, SimpleAirConditionerController, ElectricityMeter) with the
    manual AC → Building ThermalPowerDelivered connection, the residents' heat gains
    and the heating curve's heating season wired to the building, and that all mandatory inputs resolve.
3.  That the recorded ``.energy_system.yaml`` twin declares the same seven
    components and the same manual connections, and its meter reads the residents'
    and the air conditioner's electricity.
4.  That the setup completes a KPI run in which the residents warm the building and
    consume electricity.
"""

import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from hisim import component as cp
from hisim.components import building
from hisim.components import weather
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector
from hisim.components.room_thermostat import RoomThermostat
from hisim.config import SizingContext
from hisim.components.simple_air_conditioner import (
    SimpleAirConditioner,
    SimpleAirConditionerConfig,
    SimpleAirConditionerController,
    SimpleAirConditionerControllerConfig,
)
from hisim import hisim_main
from hisim import utils
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.simulationparameters import SimulationParameters
from tests.functions_for_testing import add_global_index_of_components, get_number_of_outputs

# Path to the system setup module and its recorded energy-system twin, resolved
# relative to the repository root so the tests work regardless of the working directory.
_SETUP_MODULE: str = "simple_air_conditioner_household_building_sizer"
_SETUP_MODULE_PATH: Path = Path(__file__).resolve().parent.parent / "system_setups" / (
    _SETUP_MODULE + ".py"
)
_ENERGY_SYSTEM_YAML: Path = Path(__file__).resolve().parent.parent / "energy_systems" / (
    _SETUP_MODULE + ".energy_system.yaml"
)


# ==============================================================================
# 1. Building simulates without occupancy / device heat-gain connections
# ==============================================================================


@pytest.mark.base
def test_building_simulates_without_occupancy_connections() -> None:
    """A Building with no occupancy or device heat-gain inputs runs with 0 W gains.

    The ``HeatingByResidents`` and ``HeatingByDevices`` inputs are optional
    (``mandatory=False``) so that setups without an occupancy component can run.
    When unconnected, :meth:`SingleTimeStepValues.get_input_value` returns 0,
    so internal heat gains must be 0 W and the simulation must complete without
    error.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(2021, 60)
    repo = cp.SimRepository()

    # Weather
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_simulation_parameters
    )
    my_weather.set_sim_repo(repo)
    my_weather.i_prepare_simulation()

    # Building — default German single-family home, no occupancy component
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
    my_building.set_sim_repo(repo)
    my_building.i_prepare_simulation()

    # Connect weather channels (mandatory inputs) — but deliberately leave
    # occupancy_heat_gain_channel and device_heat_gain_channel unconnected.
    my_building.temperature_outside_channel.source_output = my_weather.air_temperature_output
    my_building.altitude_channel.source_output = my_weather.altitude_output
    my_building.azimuth_channel.source_output = my_weather.azimuth_output
    my_building.direct_normal_irradiance_channel.source_output = my_weather.dni_output
    my_building.direct_horizontal_irradiance_channel.source_output = my_weather.dhi_output
    my_building.global_horizontal_irradiance_channel.source_output = my_weather.ghi_output
    my_building.direct_normal_irradiance_extra_channel.source_output = my_weather.dni_extra_output
    my_building.apparent_zenith_channel.source_output = my_weather.apparent_zenith_output

    # Sanity: the heat-gain inputs are indeed unconnected
    assert my_building.occupancy_heat_gain_channel.source_output is None
    assert my_building.device_heat_gain_channel.source_output is None

    # Allocate a single-time-step values vector and assign global indices
    number_of_outputs = get_number_of_outputs([my_weather, my_building])
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)
    add_global_index_of_components([my_weather, my_building])

    # Simulate one timestep — must not raise
    my_weather.i_simulate(0, stsv, False)
    my_building.i_simulate(0, stsv, False)

    # Internal heat gains from occupants + devices must be 0 W (unconnected → 0)
    internal_gains_index = my_building.internal_heat_gains_from_residents_and_devices_channel.global_index
    assert stsv.values[internal_gains_index] == pytest.approx(0.0, abs=1e-9)

    # The building must still produce a valid indoor-air temperature
    indoor_temp_index = my_building.indoor_air_temperature_channel.global_index
    indoor_temp = stsv.values[indoor_temp_index]
    assert isinstance(indoor_temp, (int, float))
    assert -50.0 < indoor_temp < 100.0, f"Indoor temperature {indoor_temp} out of plausible range"


# ==============================================================================
# 2. setup_function builds the correct component graph
# ==============================================================================


@pytest.mark.base
def test_setup_function_builds_correct_component_graph(tmp_path: Any) -> None:
    """The setup function creates eight components and wires them correctly.

    Uses :func:`hisim_main.initialize_from_python` to load the setup module (which
    handles the ``system_setups`` import path) with a short one-day simulation, then
    verifies:
    - exactly eight components (Building, RoomThermostat, UTSPConnector, Weather, HeatingCurveController,
      SimpleAirConditioner, SimpleAirConditionerController, ElectricityMeter);
    - the manual AC → Building ThermalPowerDelivered and HeatRemovedByCoolingInWatt
      connections are set;
    - ``prepare_calculation`` and ``connect_all_components`` succeed (all
      mandatory inputs resolve), and the building's two heat-gain inputs read the
      residents.
    """
    # Use a one-day simulation so prepare_calculation (weather data loading) is
    # fast.  Set a concrete result_directory so the setup function does not try
    # to configure the ResultPathProviderSingleton and so connect_input can write
    # its connections JSON.
    result_directory = str(tmp_path / "results")
    os.makedirs(result_directory, exist_ok=True)
    my_simulation_parameters = SimulationParameters.one_day_only(2021, 60)
    my_simulation_parameters.result_directory = result_directory

    setup_path = str(_SETUP_MODULE_PATH)
    my_sim = hisim_main.initialize_from_python(
        path_to_module=setup_path,
        my_simulation_parameters=my_simulation_parameters,
        my_module_config=None,
    )

    # ---- Verify the eight expected components are present ---------------
    component_types = {
        type(wrapped.my_component) for wrapped in my_sim.wrapped_components
    }
    assert building.Building in component_types
    assert UtspLpgConnector in component_types
    assert weather.Weather in component_types
    assert HeatingCurveController in component_types
    assert RoomThermostat in component_types
    assert SimpleAirConditioner in component_types
    assert SimpleAirConditionerController in component_types
    assert ElectricityMeter in component_types
    assert len(my_sim.wrapped_components) == 8

    # ---- Verify the manual AC → Building ThermalPowerDelivered connection --
    my_building = next(
        wrapped.my_component
        for wrapped in my_sim.wrapped_components
        if isinstance(wrapped.my_component, building.Building)
    )
    my_air_conditioner = next(
        wrapped.my_component
        for wrapped in my_sim.wrapped_components
        if isinstance(wrapped.my_component, SimpleAirConditioner)
    )
    thermal_power_input = my_building.thermal_power_delivered_channel
    assert thermal_power_input.src_object_name == my_air_conditioner.component_name
    assert thermal_power_input.src_field_name == my_air_conditioner.ThermalPowerDelivered
    cooling_input = my_building.heat_removed_by_cooling_channel
    assert cooling_input.src_object_name == my_air_conditioner.component_name
    assert cooling_input.src_field_name == my_air_conditioner.HeatDrawnForCoolingInWatt

    # ---- Verify all mandatory inputs resolve after auto-connection ---------
    # prepare_calculation auto-connects default connections; connect_all_components
    # validates that every mandatory input has a source_output.
    my_sim.prepare_calculation()
    my_sim.connect_all_components()

    # After connect_all_components, every mandatory input must be connected.
    unconnected_mandatory = [
        f"{cinput.component_name}.{cinput.field_name}"
        for wrapped in my_sim.wrapped_components
        for cinput in wrapped.component_inputs
        if cinput.is_mandatory and cinput.source_output is None
    ]
    assert not unconnected_mandatory, (
        f"Unconnected mandatory inputs: {unconnected_mandatory}"
    )

    # The residents' body heat and the heat of their devices reach the building through its default
    # connections to the occupancy component.
    assert my_building.occupancy_heat_gain_channel.src_object_name == "UTSPConnector"
    assert my_building.occupancy_heat_gain_channel.src_field_name == UtspLpgConnector.HeatingByResidents
    assert my_building.device_heat_gain_channel.src_object_name == "UTSPConnector"
    assert my_building.device_heat_gain_channel.src_field_name == UtspLpgConnector.HeatingByDevices
    # The heating curve is the building's season source: the building heats only in the heating season and cools only
    # outside it, and its occupants air only outside it.
    assert my_building.heating_season_channel.src_object_name == "HeatingCurveController"
    assert my_building.heating_season_channel.src_field_name == HeatingCurveController.HeatingSeason


# ==============================================================================
# 3. Recorded energy-system twin matches the Python setup
# ==============================================================================


@pytest.mark.base
def test_recorded_twin_structure() -> None:
    """The recorded twin declares 8 components, the two manual connections and the meter's feeds.

    Verifies that ``energy_systems/<setup>.energy_system.yaml`` is valid YAML, names the
    eight expected component classes, that the electricity meter reads the air conditioner's
    and the residents' electricity, that the building reads the residents, and that it
    declares the manual
    SimpleAirConditioner.ThermalPowerDelivered -> Building.ThermalPowerDelivered and
    SimpleAirConditioner.HeatDrawnForCoolingInWatt -> Building.HeatRemovedByCoolingInWatt
    connections. This replaced the same check against the setup's ``.scenario.json``
    twin, which retired with the v1 path on 2026-09-12; the twin is regenerated by the
    recorder and held current by the ``energy-system-freshness`` gate.
    """
    twin = yaml.safe_load(_ENERGY_SYSTEM_YAML.read_text(encoding="utf-8"))
    components = twin["components"]

    # Eight components with the expected class names
    assert {entry["class"] for entry in components.values()} == {
        "hisim.components.building.building.Building",
        "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
        "hisim.components.weather.Weather",
        "hisim.components.heating_curve.HeatingCurveController",
        "hisim.components.room_thermostat.RoomThermostat",
        "hisim.components.simple_air_conditioner.SimpleAirConditioner",
        "hisim.components.simple_air_conditioner.SimpleAirConditionerController",
        "hisim.components.electricity_meter.ElectricityMeter",
    }
    assert len(components) == 8
    assert components["ElectricityMeter"]["inputs"] == [
        {
            "from": "SimpleAirConditioner.ElectricalPowerConsumption",
            "tags": ["ELECTRICITY_CONSUMPTION_UNCONTROLLED"],
            "weight": 999,
        },
        {
            "from": "UTSPConnector.ElectricalPowerConsumption",
            "tags": ["ELECTRICITY_CONSUMPTION_UNCONTROLLED"],
            "weight": 999,
        },
    ]
    # The building reads the residents' heat gains through its default connections, a bare name in the twin.
    assert "UTSPConnector" in components["Building"]["inputs"]
    # ... and the heating season of the heating curve the same way.
    assert "HeatingCurveController" in components["Building"]["inputs"]

    # Two manual connections: AC.ThermalPowerDelivered -> Building.ThermalPowerDelivered, the
    # signed heat the building computes with, and AC.HeatDrawnForCoolingInWatt ->
    # Building.HeatRemovedByCoolingInWatt, the cooling its energy port books. The other input
    # entries are bare component names, the twin's spelling of a default connection; only these
    # name both an input port and the output feeding it.
    named = [
        feed
        for entry in components.values()
        for feed in entry.get("inputs", [])
        if isinstance(feed, dict) and "input" in feed
    ]
    assert named == [
        {"input": "HeatRemovedByCoolingInWatt", "from": "SimpleAirConditioner.HeatDrawnForCoolingInWatt"},
        {"input": "ThermalPowerDelivered", "from": "SimpleAirConditioner.ThermalPowerDelivered"},
    ]
    assert all(feed in components["Building"]["inputs"] for feed in named)

    # Building config sanity: the preset it was recorded under, plus what the setup changed
    assert components["Building"]["preset"] == "german_single_family_home"
    assert components["Building"]["config"]["number_of_apartments"] == 1.0

    # SimpleAirConditioner config sanity: the preset states every number of the sourced Carnot law, so the twin
    # carries the preset name and no override at all.
    assert components["SimpleAirConditioner"]["preset"] == "standard"
    assert "config" not in components["SimpleAirConditioner"]
    built = SimpleAirConditionerConfig.preset_standard("SimpleAirConditioner")
    assert built.nominal_cooling_power_w == 2000.0
    assert built.eta_carnot == pytest.approx(3.75 * 30.0 / 288.15, rel=1e-12)
    assert built.evaporator_approach_in_kelvin == 12.0
    assert built.condenser_approach_in_kelvin == 10.0
    assert built.minimal_refrigerant_lift_in_kelvin == 10.0
    assert not hasattr(built, "temperature_epsilon_k")

    # Controller config sanity: its preset states both numbers too, so the twin carries the
    # preset name and no override, exactly as the machine's block does.
    assert components["SimpleAirConditionerController"]["preset"] == "standard"
    assert "config" not in components["SimpleAirConditionerController"]
    built_controller = SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    assert built_controller.setpoint_temperature_c == 24.0
    assert built_controller.deadband_k == 0.5


@pytest.mark.system_setups
@utils.measure_execution_time
def test_the_setup_completes_a_kpi_run_in_which_the_residents_warm_the_house_and_buy_electricity() -> None:
    """Run the setup for one day with KPI and cost post-processing on.

    The three tests above build the component graph and inspect it; none of them runs the setup to
    completion, and none asks for KPIs -- the default post-processing options leave them off. So the
    setup could pass this suite while dying in post-processing, or while its residents warmed nothing.

    The house used to have no residents: on a January day it consumed nothing, and its ratios of the
    consumption had no value. With the residents, the building books their heat as internal gains, the
    total electricity is the residents' plus the air conditioner's, and the ratios are defined. The
    undefined-ratio convention itself is pinned by the direct tests in ``tests/test_kpi_preparation.py``.
    """
    path = Path("../system_setups/simple_air_conditioner_household_building_sizer.py")

    sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    sim_params.post_processing_options = [
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
        PostProcessingOptions.COMPUTE_CAPEX,
        PostProcessingOptions.COMPUTE_OPEX,
    ]
    result_directory = hisim_main.main(str(path), sim_params)

    result_path = Path(result_directory)
    assert (result_path / "finished.flag").is_file(), f"the run did not finish: {result_directory}"
    kpi_path = result_path / "all_kpis.json"
    assert kpi_path.is_file(), f"all_kpis.json not found in {result_directory}"

    # Every KPI is looked up by its name alone, across building objects and tags; the finder fails
    # by name when the KPI is missing or more than one entry carries it.
    finder = KpiFinder(json.loads(kpi_path.read_text(encoding="utf-8")))

    internal_gains_in_kilowatt_hour = finder.value(name="Internal energy gains")
    residents_electricity_in_kilowatt_hour = finder.value(name="Residents' total electricity consumption")
    air_conditioner_electricity_in_kilowatt_hour = finder.value(name="Electrical energy consumption")
    total_electricity_in_kilowatt_hour = finder.value(name="Total electricity consumption")
    assert internal_gains_in_kilowatt_hour > 0, "the building books no internal gains, so it has no residents"
    assert residents_electricity_in_kilowatt_hour > 0
    assert total_electricity_in_kilowatt_hour == pytest.approx(
        residents_electricity_in_kilowatt_hour + air_conditioner_electricity_in_kilowatt_hour, abs=0.1
    )
    assert finder.value(name="Ratio between total production and total consumption") == 0.0

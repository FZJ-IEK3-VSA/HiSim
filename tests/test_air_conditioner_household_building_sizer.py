"""Tests for the air-conditioner household building-sizer composed energy system.

Covers five concerns:

1.  That a :class:`~hisim.components.building.Building` whose
    ``HeatingByResidents`` and ``HeatingByDevices`` inputs are left unconnected
    (no occupancy component) still simulates correctly with zero internal heat
    gains: the two inputs are optional.
2.  That ``energy_systems/air_conditioner_household_building_sizer.composed.energy_system.yaml``
    builds the expected eight-component graph (Building, RoomThermostat, Household, Weather,
    HeatingCurveController, AirConditioner, AirConditionerController, ElectricityMeter) with the
    AC → Building connections of the heating and the cooling, the residents' heat gains
    and the heating curve's heating season wired to the building, and that all mandatory inputs resolve.
3.  That the expanded composed energy system declares the same eight
    components and expected presets, and its building and cooling assembly wire together.
4.  That the composed energy system completes a KPI run in which the residents warm the building and
    consume electricity.
5.  That a second imported air conditioner cools the same building without a change to it.
"""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from hisim import component as cp, utils
from hisim.calculation_scope import CalculationScope
from hisim.components import building, weather
from hisim.components.air_conditioner import AirConditioner, AirConditionerController
from hisim.components.building.device_channels import DeviceHeatChannels
from hisim.components.electricity_meter import ElectricityMeter
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.lpg_household import LpgHousehold
from hisim.components.room_thermostat import RoomThermostat
from hisim.config import SizingContext
from hisim.energy_system import EnergySystemEmitter, load_energy_system
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.executor import build_energy_system, simulate_energy_system
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from tests.functions_for_testing import LocalLpgStandIn, add_global_index_of_components, get_number_of_outputs, prepare_together

# Path to the canonical composed energy-system file, resolved relative to the
# repository root so the tests work regardless of the working directory.
_ENERGY_SYSTEM_YAML: Path = Path(__file__).resolve().parent.parent / "energy_systems" / (
    "air_conditioner_household_building_sizer.composed.energy_system.yaml"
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

    # Weather
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_simulation_parameters
    )

    # Building — default German single-family home, no occupancy component
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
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
    prepare_together(my_weather, my_building)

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
# 2. Composed energy system builds the correct component graph
# ==============================================================================


@pytest.mark.base
def test_setup_function_builds_correct_component_graph(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The composed energy system creates eight components and wires them correctly.

    Uses :func:`build_energy_system` to build the canonical composed energy system
    with a short one-day simulation, then verifies:
    - exactly eight components (Building, RoomThermostat, Household, Weather, HeatingCurveController,
      AirConditioner, AirConditionerController, ElectricityMeter);
    - the building reads the AC's heating and its cooling on its channels for them, and the AC's size covers the building's heating load;
    - ``prepare_calculation`` and ``connect_all_components`` succeed (all
      mandatory inputs resolve), the meter reads the residents' and the air conditioner's
      electricity, and the building's two heat-gain inputs read the residents.
    """
    LocalLpgStandIn.install(monkeypatch, 3_000.0)
    result_directory = str(tmp_path / "results")
    os.makedirs(result_directory, exist_ok=True)
    my_simulation_parameters = SimulationParameters.one_day_only(2021, 60)
    my_simulation_parameters.result_directory = result_directory

    with CalculationScope.open(label=str(_ENERGY_SYSTEM_YAML), run_directory=result_directory):
        my_sim = build_energy_system(_ENERGY_SYSTEM_YAML, my_simulation_parameters).simulator

        # ---- Verify the eight expected components are present ---------------
        component_types = {
            type(wrapped.my_component) for wrapped in my_sim.wrapped_components
        }
        assert building.Building in component_types
        assert LpgHousehold in component_types
        assert weather.Weather in component_types
        assert HeatingCurveController in component_types
        assert RoomThermostat in component_types
        assert AirConditioner in component_types
        assert AirConditionerController in component_types
        assert ElectricityMeter in component_types
        assert len(my_sim.wrapped_components) == 8

        # ---- Verify the AC → Building cooling connection --
        my_building = next(
            wrapped.my_component
            for wrapped in my_sim.wrapped_components
            if isinstance(wrapped.my_component, building.Building)
        )
        my_air_conditioner = next(
            wrapped.my_component
            for wrapped in my_sim.wrapped_components
            if isinstance(wrapped.my_component, AirConditioner)
        )
        my_meter = next(
            wrapped.my_component
            for wrapped in my_sim.wrapped_components
            if isinstance(wrapped.my_component, ElectricityMeter)
        )
        (cooling_input,) = my_building.get_channel_inputs(DeviceHeatChannels.COOLING)
        assert cooling_input.src_object_name == my_air_conditioner.component_name
        assert cooling_input.src_field_name == my_air_conditioner.HeatDrawnForCoolingInWatt
        (heating_input,) = my_building.get_channel_inputs(DeviceHeatChannels.HEATING)
        assert heating_input.src_object_name == my_air_conditioner.component_name
        assert heating_input.src_field_name == my_air_conditioner.HeatDeliveredInWatt
        heating_power_at_design_day_in_watt = my_air_conditioner.heating_curve.capacity_in_watt_at(-7.0)
        assert heating_power_at_design_day_in_watt == pytest.approx(my_building.model_parameters.max_thermal_building_demand_in_watt)

        # ---- Verify all mandatory inputs resolve after auto-connection ---------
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
    assert my_building.occupancy_heat_gain_channel.src_object_name == "Household"
    assert my_building.occupancy_heat_gain_channel.src_field_name == LpgHousehold.HeatingByResidents
    assert my_building.device_heat_gain_channel.src_object_name == "Household"
    assert my_building.device_heat_gain_channel.src_field_name == LpgHousehold.HeatingByDevices
    # The heating curve is the building's season source: the building heats only in the heating season and cools only
    # outside it, and its occupants air only outside it.
    assert my_building.heating_season_channel.src_object_name == "HeatingCurveController"
    assert my_building.heating_season_channel.src_field_name == HeatingCurveController.HeatingSeason
    # The electricity meter reads both the residents' and the air conditioner's electricity.
    meter_sources = {(cinput.src_object_name, cinput.src_field_name) for cinput in my_meter.inputs}
    assert ("Household", LpgHousehold.ElectricalPowerConsumption) in meter_sources
    assert (my_air_conditioner.component_name, AirConditioner.ElectricalPowerConsumption) in meter_sources


@pytest.mark.extendedbase
def test_two_units_cool_one_house_without_a_change_to_the_building(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second import, here of a unit that only cools, is all it takes: the building reads both, and loses what both draw from its rooms.

    A hot July day of the composed house. The run itself fails when a component's energy balance does not close. Catches a building
    that reads one unit only, whose books the second unit's cooling would be missing from.
    """
    LocalLpgStandIn.install(monkeypatch, 3_000.0)
<<<<<<< below
    document = yaml.safe_load(_ENERGY_SYSTEM_YAML.read_text(encoding="utf-8"))
    document["imports"]["bedroom"] = {**document["imports"]["cooling"], "order": 8}
    two_units = tmp_path / _ENERGY_SYSTEM_YAML.name
    two_units.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
=======
    one_import = "  air_conditioning:\n    order: 6\n    assembly: heating/air_conditioner\n"
    second_import = "  bedroom:\n    order: 8\n    assembly: cooling/air_conditioner\n"
    text = _ENERGY_SYSTEM_YAML.read_text(encoding="utf-8")
    assert text.count(one_import) == 1
    two_units = tmp_path / _ENERGY_SYSTEM_YAML.name
    two_units.write_text(text.replace(one_import, one_import + second_import), encoding="utf-8")
>>>>>>> above
    parameters = SimulationParameters(datetime(2021, 7, 20), datetime(2021, 7, 21), 900, result_directory=str(tmp_path / "results"))
    with CalculationScope.open(label=str(two_units), run_directory=parameters.result_directory):
        simulator = build_energy_system(two_units, parameters).simulator
        my_building = next(wrapped.my_component for wrapped in simulator.wrapped_components if isinstance(wrapped.my_component, building.Building))
        readers = {item.src_object_name for item in my_building.get_channel_inputs(DeviceHeatChannels.COOLING)}
        simulator.run_all_timesteps()

    assert readers == {"air_conditioning-AirConditioner", "bedroom-AirConditioner"}
    results = simulator.results_data_frame
    cooling = [column for column in results.columns if AirConditioner.HeatDrawnForCoolingInWatt in column]
    assert len(cooling) == 2
    assert results[cooling].sum().min() > 0, "one of the units never cooled"


# ==============================================================================
# 3. Canonical composed energy system expands to the expected component graph
# ==============================================================================


@pytest.mark.base
def test_recorded_twin_structure() -> None:
    """The canonical composed file expands to 8 components with expected presets and wiring."""
    expanded, _ = expand_imports(load_energy_system(_ENERGY_SYSTEM_YAML), AssemblyResolver.default())
    twin = EnergySystemEmitter.to_document(expanded)
    components = twin["components"]

    # Eight components with the expected class names
    assert {entry["class"] for entry in components.values()} == {
        "hisim.components.building.Building",
        "hisim.components.lpg_household.LpgHousehold",
        "hisim.components.weather.Weather",
        "hisim.components.heating_curve.HeatingCurveController",
        "hisim.components.room_thermostat.RoomThermostat",
        "hisim.components.air_conditioner.AirConditioner",
        "hisim.components.air_conditioner.AirConditionerController",
        "hisim.components.electricity_meter.ElectricityMeter",
    }
    assert len(components) == 8
<<<<<<< below
    # The building reads the residents' heat gains and the heating season. The unit it finds by tag when the run is wired: the test of the graph above.
=======
    # The building finds the air conditioner by its tag when the run is wired, and reads the residents' heat gains and the heating season.
    assert "air_conditioning-AirConditioner" not in components["Building"]["inputs"]
>>>>>>> above
    assert "Household" in components["Building"]["inputs"]
    assert "HeatingCurveController" in components["Building"]["inputs"]

    # Building config sanity: the preset it was recorded under, plus what the setup changed
    assert components["Building"]["preset"] == "german_single_family_home"
    assert components["Building"]["config"]["number_of_apartments"] == 1.0

<<<<<<< below
    # The assembly's default is the generic unit of 2 kW that only cools. It leaves the part load AUTO, which the size of cooling_points decides.
    assert components["cooling-AirConditioner"]["preset"] == "generic_split"
    config = components["cooling-AirConditioner"]["config"]
    assert set(config) == {"cooling_points", "heating_points"} and config["heating_points"] == []
    assert [AirConditionerRatingPoint(**point) for point in config["cooling_points"]] == AirConditionerConfig.for_generic_split(
        "AirConditioner", 2000.0, can_heat=False
    ).cooling_points
=======
    # No size stands in the file: the preset leaves it to the heating load of the building.
    assert components["air_conditioning-AirConditioner"]["preset"] == "generic_split_for_the_heating_load"
    assert "config" not in components["air_conditioning-AirConditioner"]
>>>>>>> above

    assert components["air_conditioning-AirConditionerController"]["preset"] == "standard"
    assert "config" not in components["air_conditioning-AirConditionerController"]


@pytest.mark.system_setups
@utils.measure_execution_time
def test_the_setup_completes_a_kpi_run_in_which_the_residents_warm_the_house_and_buy_electricity(tmp_path: Path) -> None:
    """Run the composed energy system for one day with KPI and cost post-processing on.

    The three tests above build the component graph and inspect it; none of them runs the system to
    completion, and none asks for KPIs -- the default post-processing options leave them off. So the
    system could pass this suite while dying in post-processing, or while its residents warmed nothing.

    The house used to have no residents: on a January day it consumed nothing, and its ratios of the
    consumption had no value. With the residents, the building books their heat as internal gains, the
    total electricity is the residents' plus the air conditioner's, and the ratios are defined. The
    undefined-ratio convention itself is pinned by the direct tests in ``tests/test_kpi_preparation.py``.
    """
    result_path = tmp_path / "results"
    sim_params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    sim_params.result_directory = str(result_path)
    sim_params.post_processing_options = [
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.WRITE_KPIS_TO_JSON,
    ]
    with CalculationScope.open(label=str(_ENERGY_SYSTEM_YAML), run_directory=str(result_path)):
        simulate_energy_system(_ENERGY_SYSTEM_YAML, sim_params)

    assert (result_path / "finished.flag").is_file(), f"the run did not finish: {result_path}"
    kpi_path = result_path / "all_kpis.json"
    assert kpi_path.is_file(), f"all_kpis.json not found in {result_path}"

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

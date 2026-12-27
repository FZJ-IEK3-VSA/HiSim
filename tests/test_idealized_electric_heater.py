"""Unit and closed-loop integration tests for :mod:`hisim.components.idealized_electric_heater`.

Verifies that :class:`IdealizedElectricHeaterController` drives :class:`IdealizedElectricHeater` from the room
thermostat's effective set points, the building's indoor air temperature and the heating curve's season via
:class:`~hisim.subcomponents.pi_thermostat.PiThermostatValve` — without reading ``Building.TheoreticalThermalBuildingDemand``
— and agrees across 60 s and 900 s timesteps while holding decisions cleanly on forced passes.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Tuple

import numpy as np
import pytest

from hisim.calculation_scope import CalculationScope
from hisim.components import building, electricity_meter, lpg_household, weather
from hisim.components.idealized_electric_heater import IdealizedElectricHeater, IdealizedElectricHeaterController, IdealizedHeaterConfig, IdealizedHeaterControllerConfig
from hisim.config import ComponentID, SizingContext
from hisim.contracts.setup_kind import SetupKind
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import SimulationHooks, Simulator
from tests.heating_season_rig import heating_season_into, room_thermostat_into
from tests.idealized_heater_rig import controller_between, heat_into
from tests.part_load_rigs import AllInputsRig

pytestmark = pytest.mark.base


def _controller_config(heating_load_in_watt: float = 8000.0) -> IdealizedHeaterControllerConfig:
    """Return the standard controller configuration, sized for a building of the given heating load."""
    return IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController").resolve(
        SizingContext(heating_load_in_watt=heating_load_in_watt)
    )


@pytest.mark.parametrize("heating_load_in_watt", [2550.0, 7727.0, 159_386.0])
def test_the_maximum_power_follows_the_heating_load_of_the_building(heating_load_in_watt: float) -> None:
    """Catches a fixed maximum: 50 kW held a building with 159 kW heating load up to 11 K below its set point.

    A room far below its set point is heated with six times the heating load, however large the building is.
    """
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=_controller_config(heating_load_in_watt),
    )
    stsv, fakes = AllInputsRig.build(controller)
    inputs = {
        IdealizedElectricHeaterController.TemperatureIndoorAir: 15.0,
        IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
        IdealizedElectricHeaterController.HeatingSeason: 1.0,
    }
    for _ in range(10):
        outputs = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=0)
    assert outputs[IdealizedElectricHeaterController.ThermalPowerSetInWatt] == pytest.approx(6.0 * heating_load_in_watt)


@pytest.mark.parametrize("invalid_power", [0.0, -5000.0, float("nan"), float("inf")])
def test_controller_config_refuses_non_positive_or_non_finite_power(invalid_power: float) -> None:
    """Refuses invalid reference thermal powers at config construction."""
    with pytest.raises(ValueError, match="maximum_thermal_power_in_watt"):
        IdealizedHeaterControllerConfig(
            component_id=ComponentID(name="IdealizedHeaterController"),
            maximum_thermal_power_in_watt=invalid_power,
        )


def test_controller_has_no_theoretical_demand_input() -> None:
    """Guard against re-introducing Building.TheoreticalThermalBuildingDemand on IdealizedElectricHeaterController."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=params,
        config=_controller_config(),
    )
    input_names = {channel.field_name for channel in controller.inputs}
    assert "TheoreticalThermalBuildingDemand" not in input_names
    assert {
        IdealizedElectricHeaterController.TemperatureIndoorAir,
        IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius,
        IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius,
        IdealizedElectricHeaterController.HeatingSeason,
    } == input_names


def test_controller_heats_in_season_cools_out_of_season_and_obeys_cooling_enabled() -> None:
    """Heating runs in the heating season, cooling runs outside it only when cooling_enabled is True."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=params,
        config=_controller_config(),
    )
    heating_out = AllInputsRig.step_once(
        controller,
        {
            IdealizedElectricHeaterController.TemperatureIndoorAir: 19.0,
            IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
            IdealizedElectricHeaterController.HeatingSeason: 1.0,
        },
    )
    assert heating_out[IdealizedElectricHeaterController.ThermalPowerSetInWatt] > 0.0

    cooling_controller = IdealizedElectricHeaterController(
        my_simulation_parameters=params,
        config=_controller_config(),
    )
    cooling_out = AllInputsRig.step_once(
        cooling_controller,
        {
            IdealizedElectricHeaterController.TemperatureIndoorAir: 26.0,
            IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
            IdealizedElectricHeaterController.HeatingSeason: 0.0,
        },
    )
    assert cooling_out[IdealizedElectricHeaterController.ThermalPowerSetInWatt] < 0.0

    no_cooling_config = _controller_config()
    no_cooling_config.cooling_enabled = False
    no_cooling_controller = IdealizedElectricHeaterController(
        my_simulation_parameters=params, config=no_cooling_config
    )
    off_out = AllInputsRig.step_once(
        no_cooling_controller,
        {
            IdealizedElectricHeaterController.TemperatureIndoorAir: 26.0,
            IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
            IdealizedElectricHeaterController.HeatingSeason: 0.0,
        },
    )
    assert off_out[IdealizedElectricHeaterController.ThermalPowerSetInWatt] == 0.0


def test_controller_holds_decision_and_state_on_forced_pass() -> None:
    """Forced convergence republishes the last unforced pass's command even if inputs change."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=params,
        config=_controller_config(),
    )
    stsv, fakes = AllInputsRig.build(controller)
    cold_inputs = {
        IdealizedElectricHeaterController.TemperatureIndoorAir: 19.0,
        IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
        IdealizedElectricHeaterController.HeatingSeason: 1.0,
    }
    warm_inputs = {**cold_inputs, IdealizedElectricHeaterController.TemperatureIndoorAir: 23.0}
    controller.i_save_state()
    controller.i_restore_state()
    unforced = AllInputsRig.step(controller, stsv, fakes, cold_inputs, timestep=0)
    assert unforced[IdealizedElectricHeaterController.ThermalPowerSetInWatt] > 0.0

    controller.i_restore_state()
    forced = AllInputsRig.step(controller, stsv, fakes, warm_inputs, timestep=0, force_convergence=True)
    assert forced[IdealizedElectricHeaterController.ThermalPowerSetInWatt] == unforced[
        IdealizedElectricHeaterController.ThermalPowerSetInWatt
    ]
    controller.i_save_state()
    assert controller.state_at_step_start.state == 1
    assert controller.state_at_step_start.opening > 0.0


def _run_idealized_winter_day(tmp_path: Path, seconds_per_timestep: int) -> Tuple[float, float, float]:
    """Run the idealized heater rig for one winter day and return (heating_kwh, mean_t_air_c, min_t_air_c)."""
    result_dir = tmp_path / f"res_{seconds_per_timestep}"
    params = SimulationParameters(
        start_date=datetime.datetime(2021, 1, 1),
        end_date=datetime.datetime(2021, 1, 2),
        seconds_per_timestep=seconds_per_timestep,
    )
    params.result_directory = str(result_dir)
    my_sim = Simulator(
        module_directory=str(tmp_path),
        my_simulation_parameters=params,
        module_filename=f"idealized_{seconds_per_timestep}",
        hooks=SimulationHooks.unchecked(),
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(params)

    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=params)
    my_heater = IdealizedElectricHeater(
        my_simulation_parameters=params,
        config=IdealizedHeaterConfig.preset_standard("IdealizedElectricHeater"),
    )
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building").resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=my_weather_config.heating_reference_temperature_in_celsius
        )
    )
    my_building = building.Building(config=my_building_config, my_simulation_parameters=params)
    my_occupancy = lpg_household.LpgHousehold(
        config=lpg_household.LpgHouseholdConfig.preset_couple_both_at_work("Household"),
        my_simulation_parameters=params,
    )
    my_building.connect_only_predefined_connections(my_weather, my_occupancy)
    heat_into(my_building, my_heater)
    my_room_thermostat = room_thermostat_into(my_building)
    my_curve = heating_season_into(my_building, my_weather, my_room_thermostat)
    my_controller = controller_between(my_building, my_heater, my_room_thermostat, my_curve)
    my_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=params,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
    for component in (my_weather, my_occupancy, my_building, my_room_thermostat, my_curve, my_controller, my_heater):
        my_sim.add_component(component)
    my_sim.add_component(my_meter, connect_automatically=True)

    with CalculationScope.open(label=f"idealized_{seconds_per_timestep}", run_directory=str(result_dir)):
        my_sim.run_all_timesteps()

    df = my_sim.results_data_frame
    dt_h = seconds_per_timestep / 3600.0
    heating_kwh = float(df["IdealizedElectricHeater - HeatingPowerDelivered [Heating - W]"].sum() * dt_h / 1000.0)
    t_air = df["Building - TemperatureIndoorAir [Temperature - °C]"].to_numpy(dtype=float)
    return heating_kwh, float(np.mean(t_air)), float(np.min(t_air))


def test_idealized_heater_holds_room_temperature_and_agrees_between_60s_and_900s(tmp_path: Path) -> None:
    """Closed-loop PI control holds the room near 20 °C and agrees within 1% between 60 s and 900 s."""
    heat_900, mean_900, min_900 = _run_idealized_winter_day(tmp_path, 900)
    heat_60, mean_60, min_60 = _run_idealized_winter_day(tmp_path, 60)

    assert heat_900 > 50.0
    assert abs(heat_900 - heat_60) / heat_60 < 0.01
    assert abs(mean_900 - 20.0) < 0.1
    assert abs(mean_60 - 20.0) < 0.1
    assert min_900 >= 19.5
    assert min_60 >= 19.5

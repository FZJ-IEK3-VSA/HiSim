"""Unit tests of the idealized electric heater's controller in :mod:`hisim.components.idealized_electric_heater`.

The controller follows the room thermostat, the room temperature and the heating season, and holds its decision in a forced
pass. ``tests/test_electric_heaters_time_resolution.py`` runs it with a building.
"""

from __future__ import annotations

import pytest

from hisim.components.idealized_electric_heater import IdealizedElectricHeaterController, IdealizedHeaterControllerConfig
from hisim.config import ComponentID, ConfigSizingError, SizingContext
from hisim.simulationparameters import SimulationParameters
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


def test_a_sized_value_the_configuration_refuses_is_a_sizing_error_with_its_field() -> None:
    """Catches a refusal that leaves the sizing as a plain ValueError, which no file location is added to."""
    with pytest.raises(ConfigSizingError, match=r"maximum_thermal_power_in_watt.*0\.0"):
        _controller_config(heating_load_in_watt=0.0)


def test_explicit_positive_maximum_thermal_power_is_preserved_and_commanded() -> None:
    """A stated positive maximum_thermal_power_in_watt is kept across resolve() and caps full-opening output."""
    explicit_power = 12_000.0
    config = IdealizedHeaterControllerConfig(
        component_id=ComponentID(name="IdealizedHeaterController"),
        maximum_thermal_power_in_watt=explicit_power,
    ).resolve(SizingContext(heating_load_in_watt=8000.0))
    assert config.maximum_thermal_power_in_watt == pytest.approx(explicit_power)

    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=config,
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
    assert outputs[IdealizedElectricHeaterController.ThermalPowerSetInWatt] == pytest.approx(explicit_power)


def test_unresolved_preset_raises_central_sizing_error_naming_field() -> None:
    """Constructing the controller from an unresolved preset runs the central auto_fields guard."""
    with pytest.raises(ConfigSizingError, match=r"(?s)maximum_thermal_power_in_watt.*resolve"):
        IdealizedElectricHeaterController(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
            config=IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController"),
        )


@pytest.mark.parametrize("invalid_power", [0.0, -5000.0, float("nan"), float("inf")])
def test_mutated_invalid_maximum_power_is_refused_at_build_and_prepare(invalid_power: float) -> None:
    """Revalidates maximum_thermal_power_in_watt in __init__ and i_prepare_simulation after config mutation."""
    params = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    mutated_before_init = _controller_config()
    mutated_before_init.maximum_thermal_power_in_watt = invalid_power
    with pytest.raises(ValueError, match="maximum_thermal_power_in_watt"):
        IdealizedElectricHeaterController(my_simulation_parameters=params, config=mutated_before_init)

    controller = IdealizedElectricHeaterController(my_simulation_parameters=params, config=_controller_config())
    controller.config.maximum_thermal_power_in_watt = invalid_power
    with pytest.raises(ValueError, match="maximum_thermal_power_in_watt"):
        controller.i_prepare_simulation()


@pytest.mark.parametrize(
    ("heating_season", "room_in_celsius", "set_heating_in_celsius", "set_cooling_in_celsius", "expected_direction"),
    [
        (1.0, 19.0, 20.0, 25.0, 1),
        (0.0, 26.0, 20.0, 25.0, -1),
        (0.0, 19.0, 20.0, 25.0, 0),  # a cold room outside the heating season is not heated
        (1.0, 26.0, 20.0, 25.0, 0),  # a warm room in the heating season is not cooled
        (1.0, 19.0, 17.0, 25.0, 0),  # the same cold room with a lower heating set point
        (0.0, 26.0, 20.0, 28.0, 0),  # the same warm room with a higher cooling set point
    ],
)
def test_the_season_and_the_set_points_decide_between_heating_cooling_and_nothing(
    heating_season: float,
    room_in_celsius: float,
    set_heating_in_celsius: float,
    set_cooling_in_celsius: float,
    expected_direction: int,
) -> None:
    """Catches a controller that ignores a set point, heats or cools in the wrong season, or scales the power wrongly.

    A room 1 K from its set point asks for all the power, ``1 K / 2 K + 0.5``, after a few passes: 6 * 8000 W = 48 kW.
    """
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=_controller_config(heating_load_in_watt=8000.0),
    )
    stsv, fakes = AllInputsRig.build(controller)
    inputs = {
        IdealizedElectricHeaterController.TemperatureIndoorAir: room_in_celsius,
        IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: set_heating_in_celsius,
        IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: set_cooling_in_celsius,
        IdealizedElectricHeaterController.HeatingSeason: heating_season,
    }
    for _ in range(10):
        outputs = AllInputsRig.step(controller, stsv, fakes, inputs, timestep=0)
    assert outputs[IdealizedElectricHeaterController.ThermalPowerSetInWatt] == pytest.approx(expected_direction * 48_000.0)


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


def test_cooling_integral_updates_once_per_step_with_anti_windup_and_resets_in_heating_season() -> None:
    """Verifies integral_cooling updates once per committed step, halts at saturation, and resets on season switch."""
    controller = IdealizedElectricHeaterController(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900),
        config=_controller_config(heating_load_in_watt=8000.0),
    )
    stsv, fakes = AllInputsRig.build(controller)
    warm_room = {
        IdealizedElectricHeaterController.TemperatureIndoorAir: 25.5,
        IdealizedElectricHeaterController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
        IdealizedElectricHeaterController.EffectiveSetCoolingTemperatureInCelsius: 25.0,
        IdealizedElectricHeaterController.HeatingSeason: 0.0,
    }
    # 0.5 K cooling error over 900 s: (0.5 / 2.0) * (900 / 3600) = 0.0625 per step regardless of pass count
    for timestep, unforced_passes in enumerate((1, 5)):
        controller.i_save_state()
        for _ in range(unforced_passes):
            controller.i_restore_state()
            outputs = AllInputsRig.step(controller, stsv, fakes, warm_room, timestep=timestep)
        controller.i_restore_state()
        AllInputsRig.step(controller, stsv, fakes, warm_room, timestep=timestep, force_convergence=True)
        assert outputs[IdealizedElectricHeaterController.ThermalPowerSetInWatt] < 0.0
        assert controller.state_of_last_free_pass.integral_heating == 0.0
        assert controller.state_of_last_free_pass.integral_cooling == pytest.approx(0.0625 * (timestep + 1), abs=1e-12)

    # Anti-windup at lower saturation (room cool enough that cooling opening == 0.0 with negative cooling error)
    controller.i_save_state()
    cool_room = {**warm_room, IdealizedElectricHeaterController.TemperatureIndoorAir: 22.0}
    for _ in range(10):
        controller.i_restore_state()
        AllInputsRig.step(controller, stsv, fakes, cool_room, timestep=2)
    assert controller.state_of_last_free_pass.opening == 0.0
    assert controller.state_of_last_free_pass.integral_cooling == pytest.approx(0.125, abs=1e-12)

    # Entering the heating season clears integral_cooling
    controller.i_save_state()
    in_season = {**warm_room, IdealizedElectricHeaterController.TemperatureIndoorAir: 19.5, IdealizedElectricHeaterController.HeatingSeason: 1.0}
    AllInputsRig.step(controller, stsv, fakes, in_season, timestep=3)
    assert controller.state_of_last_free_pass.integral_cooling == 0.0
    assert controller.state_of_last_free_pass.integral_heating == pytest.approx(0.0625, abs=1e-12)

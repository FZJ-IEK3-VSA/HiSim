"""The minimum firing time and minimum pause of gas, oil and hydrogen burners (:class:`hisim.components.generic_boiler_burner.BurnerTimes`).

The boiler keeps the times, its controller has none: the controller asks for heat as the stores need it. The times of
the pellet and wood-chip burners are tested in ``test_generic_boiler.py``.
"""

from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components import generic_boiler
from hisim.components.generic_boiler import BurnerTimes, GenericBoiler, GenericBoilerConfig, GenericBoilerController, GenericBoilerControllerConfig
from hisim.config import SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig
from tests.test_generic_boiler import BurnerSequence

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    ("energy_carrier", "expected_firing_time_in_seconds", "expected_pause_in_seconds"),
    [
        (lt.LoadTypes.GAS, 120.0, 600.0),
        (lt.LoadTypes.GREEN_HYDROGEN, 120.0, 600.0),
        (lt.LoadTypes.OIL, 120.0, 300.0),
        (lt.LoadTypes.PELLETS, 1800.0, 900.0),
        (lt.LoadTypes.WOOD_CHIPS, 3600.0, 1800.0),
    ],
)
def test_every_fuel_has_the_minimum_times_of_its_source(
    energy_carrier: lt.LoadTypes, expected_firing_time_in_seconds: float, expected_pause_in_seconds: float
) -> None:
    """Catches a fuel that gets the times of another one, or none."""
    assert BurnerTimes.of_fuel(energy_carrier=energy_carrier) == BurnerTimes(
        minimum_firing_time_in_seconds=expected_firing_time_in_seconds, minimum_pause_in_seconds=expected_pause_in_seconds
    )


def test_a_carrier_without_a_burner_is_refused() -> None:
    """Catches a new fuel that would get no minimum times without a word."""
    with pytest.raises(ValueError, match="No burner minimum times for the carrier"):
        BurnerTimes.of_fuel(energy_carrier=lt.LoadTypes.DISTRICTHEATING)


@pytest.mark.parametrize(
    ("preset", "minimum_pause_in_steps"),
    [(GenericBoilerConfig.preset_condensing_gas, 10), (GenericBoilerConfig.preset_hydrogen, 10), (GenericBoilerConfig.preset_oil, 5)],
)
def test_a_modulating_burner_at_60_s_burns_two_minutes_and_then_pauses(
    preset: Callable[[str], GenericBoilerConfig], minimum_pause_in_steps: int
) -> None:
    """Catches a gas or oil burner that lights every other minute because its buffer sits at its set temperature.

    The burner is asked to burn for one step and to stop in the next. It burns that step too, at its minimal power into
    the buffer and not into the hot-water tank, and then stays out for its minimum pause although asked to burn.
    """
    commands = [BurnerSequence.ASK_TO_BURN, BurnerSequence.ASK_TO_STOP, BurnerSequence.ASK_TO_STOP]
    commands += [BurnerSequence.ASK_TO_BURN] * minimum_pause_in_steps
    boiler, fuel_in_watt, buffer_heat_in_watt, tank_heat_in_watt = BurnerSequence.fuel_burnt_per_step(preset, 60, commands)

    assert BurnerSequence.lit_steps(fuel_in_watt) == [True, True] + [False] * minimum_pause_in_steps + [True]
    assert fuel_in_watt[1] == pytest.approx(boiler.burner.minimal_power_in_watt)
    assert 0.0 < buffer_heat_in_watt[1] <= fuel_in_watt[1]
    assert not any(tank_heat_in_watt)


@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
def test_at_coarse_steps_a_gas_burner_lights_and_stops_as_asked_and_the_boiler_says_so(
    seconds_per_timestep: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a 10-minute pause stretched to a whole step of 15 or 60 minutes, and one dropped without a warning."""
    warnings: List[str] = []
    monkeypatch.setattr(generic_boiler.log, "warning", warnings.append)
    commands = [BurnerSequence.ASK_TO_BURN, BurnerSequence.ASK_TO_STOP] * 2 + [BurnerSequence.ASK_TO_BURN]

    _, fuel_in_watt, _, _ = BurnerSequence.fuel_burnt_per_step(GenericBoilerConfig.preset_condensing_gas, seconds_per_timestep, commands)

    assert BurnerSequence.lit_steps(fuel_in_watt) == [True, False, True, False, True]
    assert ["minimum firing time" in warnings[0], "minimum pause" in warnings[1], len(warnings)] == [True, True, 2]


def test_the_pass_that_is_thrown_away_does_not_light_the_burner() -> None:
    """Catches a burner state that leaks from an earlier pass of the step into the pass that is kept.

    The first pass asks for fire, the second, after the restore, does not. The burner was never lit in a kept step, so
    nothing holds it lit in the next one.
    """
    config = GenericBoilerConfig.preset_condensing_gas("Boiler").resolve(SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1))
    boiler = GenericBoiler(SimulationParameters.one_day_only(2021, 60), config)
    stsv, fakes = AllInputsRig.build(boiler)

    def one_pass(mode: HeatingMode, timestep: int) -> float:
        """Run one pass that asks for space heating or for nothing; return the fuel power, in W."""
        lift_in_kelvin, signal = (10.0, 1.0) if mode == HeatingMode.SPACE_HEATING else (0.0, 0.0)
        values = {
            GenericBoiler.ControlSignal: signal,
            GenericBoiler.OperatingMode: float(mode.value),
            GenericBoiler.TemperatureDelta: lift_in_kelvin,
            GenericBoiler.WaterInputTemperatureSh: 35.0,
            GenericBoiler.WaterInputTemperatureDhw: 45.0,
            GenericBoiler.SupplyTemperatureSetForDHWInCelsius: 70.0,
            GenericBoiler.RequestedPartLoadRatioDhw: 1.0,
            GenericBoiler.RequestedPartLoadRatioSh: 1.0,
            GenericBoiler.IsModulating: 1.0,
        }
        boiler.i_restore_state()
        AllInputsRig.step(boiler, stsv, fakes, values, timestep=timestep)
        return float(stsv.values[boiler.total_fuel_input_power_channel.global_index])

    assert one_pass(HeatingMode.SPACE_HEATING, timestep=0) > 0.0
    assert one_pass(HeatingMode.OFF, timestep=0) == 0.0
    boiler.i_save_state()
    assert one_pass(HeatingMode.OFF, timestep=1) == 0.0


class ControllerSteps:
    """The boiler's controller with hot water on fake inputs, stepped with chosen store temperatures; a namespace."""

    @staticmethod
    def build(preset: Callable[[str], GenericBoilerControllerConfig], seconds_per_timestep: int) -> Callable[..., Dict[str, float]]:
        """Return a function that runs one kept step for a buffer and a tank temperature and returns the outputs by name.

        Args:
            preset: The controller's preset.
            seconds_per_timestep: The step length, in s.
        """
        config = preset("Controller").resolve(SizingContext(maximal_thermal_power_in_watt=20000.0, minimal_thermal_power_in_watt=4000.0))
        config.with_domestic_hot_water_preparation = True
        controller = GenericBoilerController(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)
        stsv, fakes = AllInputsRig.build(controller)

        def step(timestep: int, *, buffer_in_celsius: float, tank_in_celsius: float, tank_end_without_boiler_in_celsius: float) -> Dict[str, float]:
            """Run one step in the heating season at a heating curve of 45 °C."""
            controller.i_restore_state()
            outputs = AllInputsRig.step(
                controller,
                stsv,
                fakes,
                {
                    GenericBoilerController.WaterTemperatureInputFromWaterStorage: buffer_in_celsius,
                    GenericBoilerController.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_in_celsius,
                    GenericBoilerController.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius: buffer_in_celsius,
                    GenericBoilerController.ActualPartLoadRatioSh: 1.0,
                    GenericBoilerController.ActualControlSignalShAsFraction: 1.0,
                    GenericBoilerController.SpaceHeatingSupplyTemperatureSetInCelsius: 45.0,
                    GenericBoilerController.HeatingSeason: 1.0,
                    GenericBoilerController.WaterTemperatureInputFromDHWStorage: tank_in_celsius,
                    GenericBoilerController.WaterTemperatureAtEndOfStepFromDHWStorageInCelsius: tank_end_without_boiler_in_celsius,
                    GenericBoilerController.WaterTemperatureAtEndOfStepWithoutBoilerFromDHWStorageInCelsius: tank_end_without_boiler_in_celsius,
                    GenericBoilerController.ActualPartLoadRatioDhw: 0.0,
                },
                timestep=timestep,
            )
            controller.i_save_state()
            return outputs

        return step


@pytest.mark.parametrize("preset", [GenericBoilerControllerConfig.preset_modulating, GenericBoilerControllerConfig.preset_on_off])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_the_controller_switches_as_the_buffer_asks_from_the_first_step_on(
    preset: Callable[[str], GenericBoilerControllerConfig], seconds_per_timestep: int
) -> None:
    """Catches a controller that holds its mode for a time of its own, or stays off at the start of a run."""
    step = ControllerSteps.build(preset, seconds_per_timestep)
    modes = [
        HeatingMode(int(step(number, buffer_in_celsius=buffer, tank_in_celsius=62.0, tank_end_without_boiler_in_celsius=62.0)["OperatingMode"]))
        for number, buffer in enumerate([35.0, 65.0, 35.0, 65.0])
    ]
    assert modes == [HeatingMode.SPACE_HEATING, HeatingMode.OFF] * 2


def test_a_hot_water_step_another_heater_covers_sends_no_signal() -> None:
    """Catches an on/off controller that asks for no hot water but still sends the signal of full power.

    At 900 s a tank at 45 °C calls for hot water, and in the same step a solar collector brings it to 62 °C, above the
    60 °C aim. The controller requests a ratio of 0. A pellet burner its minimum firing time holds lit would burn at the
    power of the signal, so the signal is 0, which is the burner's minimal power.
    """
    step = ControllerSteps.build(GenericBoilerControllerConfig.preset_on_off, 900)
    outputs = step(0, buffer_in_celsius=65.0, tank_in_celsius=45.0, tank_end_without_boiler_in_celsius=62.0)
    assert outputs["OperatingMode"] == HeatingMode.DOMESTIC_HOT_WATER.value
    assert outputs[GenericBoilerController.RequestedPartLoadRatioDhw] == 0.0
    assert outputs[GenericBoilerController.ControlSignalToGenericBoiler] == 0.0

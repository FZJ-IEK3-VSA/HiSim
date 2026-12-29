"""The minimum firing time and minimum pause of gas, oil and hydrogen burners (:class:`hisim.components.generic_boiler_burner.BurnerTimes`).

The boiler keeps the times, its controller has none: the controller asks for heat as the stores need it. The times of
the pellet and wood-chip burners are tested in ``test_generic_boiler.py``.
"""

import dataclasses
import itertools
from typing import Any, Callable, Dict, List, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components import generic_boiler
from hisim.components.generic_boiler import BurnerState, BurnerTimes, GenericBoiler, GenericBoilerConfig, GenericBoilerController, GenericBoilerControllerConfig
from hisim.config import SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig
from tests.test_generic_boiler import BurnerSequence

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    ("energy_carrier", "expected_firing_time_in_seconds", "expected_pause_in_seconds", "pause_holds_back_hot_water"),
    [
        (lt.LoadTypes.GAS, 120.0, 600.0, False),
        (lt.LoadTypes.GREEN_HYDROGEN, 120.0, 600.0, False),
        (lt.LoadTypes.OIL, 120.0, 300.0, False),
        (lt.LoadTypes.PELLETS, 1800.0, 900.0, True),
        (lt.LoadTypes.WOOD_CHIPS, 3600.0, 1800.0, True),
    ],
)
def test_every_fuel_has_minimum_times_of_its_own(
    energy_carrier: lt.LoadTypes,
    expected_firing_time_in_seconds: float,
    expected_pause_in_seconds: float,
    pause_holds_back_hot_water: bool,
) -> None:
    """Catches a fuel that gets the times of another one, or none."""
    assert BurnerTimes.of_fuel(energy_carrier=energy_carrier) == BurnerTimes(
        minimum_firing_time_in_seconds=expected_firing_time_in_seconds,
        minimum_pause_in_seconds=expected_pause_in_seconds,
        pause_holds_back_hot_water=pause_holds_back_hot_water,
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
    assert boiler.burner.minimal_power_in_watt == pytest.approx(0.2 * boiler.burner.maximal_power_in_watt)
    efficiency = boiler.burner.efficiency_at(
        burner_power_in_watt=fuel_in_watt[1], return_temperature_in_celsius=BurnerSequence.SPACE_HEATING_RETURN_IN_CELSIUS
    )
    assert buffer_heat_in_watt[1] == pytest.approx(fuel_in_watt[1] * efficiency)
    assert not any(tank_heat_in_watt)


@pytest.mark.parametrize(
    ("preset", "steps_until_the_flame_may_go_out", "lights_for_hot_water"),
    [
        (GenericBoilerConfig.preset_condensing_gas, 2, True),
        (GenericBoilerConfig.preset_hydrogen, 2, True),
        (GenericBoilerConfig.preset_oil, 2, True),
        (GenericBoilerConfig.preset_pellets, 30, False),
        (GenericBoilerConfig.preset_wood_chips, 60, False),
    ],
)
def test_the_pause_of_a_gas_oil_or_hydrogen_burner_does_not_hold_back_hot_water(
    preset: Callable[[str], GenericBoilerConfig], steps_until_the_flame_may_go_out: int, lights_for_hot_water: bool
) -> None:
    """Catches a tank that waits up to ten minutes for a gas burner, which on the real boiler lights at once.

    One minute into the pause the burner is asked for space heating and stays out. In the next minute it is asked for
    hot water: a gas, oil or hydrogen burner lights, a pellet or wood-chip burner finishes its pause.
    """
    charge_hot_water = (1.0, float(HeatingMode.DOMESTIC_HOT_WATER.value), 5.0)
    commands = [BurnerSequence.ASK_TO_BURN] * steps_until_the_flame_may_go_out
    commands += [BurnerSequence.ASK_TO_STOP, BurnerSequence.ASK_TO_BURN, charge_hot_water]
    is_modulating = lights_for_hot_water  # the burners that modulate are the ones whose pause is for space heating only

    _, fuel_in_watt, _, tank_heat_in_watt = BurnerSequence.fuel_burnt_per_step(preset, 60, commands, is_modulating=is_modulating)

    assert BurnerSequence.lit_steps(fuel_in_watt)[-3:] == [False, False, lights_for_hot_water]
    assert (tank_heat_in_watt[-1] > 0.0) is lights_for_hot_water


def test_at_900_s_a_gas_burner_lights_and_stops_as_asked() -> None:
    """Catches a 10-minute pause stretched to a whole step of 15 minutes."""
    commands = [BurnerSequence.ASK_TO_BURN, BurnerSequence.ASK_TO_STOP] * 2 + [BurnerSequence.ASK_TO_BURN]
    _, fuel_in_watt, _, _ = BurnerSequence.fuel_burnt_per_step(GenericBoilerConfig.preset_condensing_gas, 900, commands)
    assert BurnerSequence.lit_steps(fuel_in_watt) == [True, False, True, False, True]


@pytest.mark.parametrize(
    ("preset", "seconds_per_timestep", "expected_limits"),
    [
        (GenericBoilerConfig.preset_condensing_gas, 60, {("minimum pause", "simplification")}),
        (GenericBoilerConfig.preset_condensing_gas, 300, {("minimum firing time", "shorter"), ("minimum pause", "simplification")}),
        (GenericBoilerConfig.preset_condensing_gas, 900, {("minimum firing time", "shorter"), ("minimum pause", "shorter")}),
        (GenericBoilerConfig.preset_pellets, 900, set()),
    ],
)
def test_the_boiler_logs_each_limit_of_its_burner_times_once(
    preset: Callable[[str], GenericBoilerConfig],
    seconds_per_timestep: int,
    expected_limits: set[Tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a time that does nothing at the run's step length, or a simplified pause, that no message tells of."""
    warnings: List[str] = []
    monkeypatch.setattr(generic_boiler.log, "warning", warnings.append)
    config = preset("Boiler").resolve(SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1))
    GenericBoiler(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)
    found = [
        (name, kind)
        for warning in warnings
        for name in ("minimum firing time", "minimum pause")
        for kind in ("shorter", "simplification")
        if name in warning and kind in warning
    ]
    assert len(found) == len(warnings) == len(expected_limits)
    assert set(found) == expected_limits


@pytest.mark.parametrize(
    ("seconds_per_timestep", "lift_in_kelvin", "requested_hot_water_ratio"),
    [(60, 0.0, 1.0), (900, 10.0, 0.0)],
)
def test_a_burner_held_in_hot_water_mode_burns_at_its_minimal_power_whatever_the_signal(
    seconds_per_timestep: int, lift_in_kelvin: float, requested_hot_water_ratio: float
) -> None:
    """Catches a held pellet burner that follows a signal of full power nobody asks for.

    A solar collector brings the tank to its aim alone. The on/off controller is still in hot-water mode with a signal
    of 1, but asks for no lift at 60 s, or for a ratio of 0 at 900 s. The burner, lit in the step before, burns on at a
    twelfth of its power into the buffer.
    """
    config = GenericBoilerConfig.preset_pellets("Boiler").resolve(SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1))
    boiler = GenericBoiler(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)
    stsv, fakes = AllInputsRig.build(boiler)
    charge = {
        GenericBoiler.ControlSignal: 1.0,
        GenericBoiler.OperatingMode: float(HeatingMode.DOMESTIC_HOT_WATER.value),
        GenericBoiler.TemperatureDelta: 10.0,
        GenericBoiler.WaterInputTemperatureSh: 35.0,
        GenericBoiler.WaterInputTemperatureDhw: 45.0,
        GenericBoiler.SupplyTemperatureSetForDHWInCelsius: 70.0,
        GenericBoiler.RequestedPartLoadRatioDhw: 1.0,
    }
    AllInputsRig.step(boiler, stsv, fakes, charge)
    boiler.i_save_state()
    covered = {GenericBoiler.TemperatureDelta: lift_in_kelvin, GenericBoiler.RequestedPartLoadRatioDhw: requested_hot_water_ratio}
    outputs = AllInputsRig.step(boiler, stsv, fakes, {**charge, **covered}, timestep=1)

    fuel_in_watt = float(stsv.values[boiler.total_fuel_input_power_channel.global_index])
    assert fuel_in_watt == pytest.approx(boiler.burner.maximal_power_in_watt / 12)
    assert outputs[GenericBoiler.ActualPartLoadRatioSh] == 1.0
    assert outputs[GenericBoiler.ThermalPowerGenerationSh] == pytest.approx(
        fuel_in_watt * boiler.efficiency_curve.efficiency_at_part_load
    )
    assert outputs[GenericBoiler.ThermalOutputPowerDhw] == 0.0


def test_a_held_burner_without_flow_reports_that_it_did_not_run() -> None:
    """Catches a held burner that burns nothing, as its radiators have closed, but reports a whole step of heating."""
    config = GenericBoilerConfig.preset_condensing_gas("Boiler").resolve(SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1))
    config = dataclasses.replace(config, pumps_space_heating_loop=False)
    boiler = GenericBoiler(SimulationParameters.one_day_only(2021, 60), config)
    boiler.committed_burner_state = BurnerState(is_lit=True, seconds_in_state=60.0)
    stsv, fakes = AllInputsRig.build(boiler)
    outputs = AllInputsRig.step(
        boiler,
        stsv,
        fakes,
        {
            GenericBoiler.OperatingMode: float(HeatingMode.OFF.value),
            GenericBoiler.WaterInputTemperatureSh: 35.0,
            GenericBoiler.WaterInputTemperatureDhw: 45.0,
            GenericBoiler.SupplyTemperatureSetForShInCelsius: 45.0,
            GenericBoiler.IsModulating: 1.0,
        },
    )
    assert float(stsv.values[boiler.total_fuel_input_power_channel.global_index]) == 0.0
    assert outputs[GenericBoiler.ActualPartLoadRatioSh] == 0.0


@pytest.mark.parametrize(
    "preset",
    [
        GenericBoilerConfig.preset_condensing_gas,
        GenericBoilerConfig.preset_hydrogen,
        GenericBoilerConfig.preset_oil,
        GenericBoilerConfig.preset_pellets,
        GenericBoilerConfig.preset_wood_chips,
    ],
)
def test_a_burner_that_may_be_held_lit_needs_a_minimal_power(preset: Callable[[str], GenericBoilerConfig]) -> None:
    """Catches a boiler of 0 W minimal power that is held lit and heats nothing; without a minimum firing time it is built."""
    config = preset("Boiler").resolve(SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1))
    config = dataclasses.replace(config, minimal_thermal_power_in_watt=0.0)
    parameters = SimulationParameters.one_day_only(2021, 900)
    with pytest.raises(ValueError, match="minimal_thermal_power_in_watt must be above 0"):
        GenericBoiler(parameters, config)
    GenericBoiler(parameters, dataclasses.replace(config, minimum_firing_time_in_seconds=0.0))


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


class CoupledBoiler:
    """A boiler and its controller on fake inputs with a small buffer between them; a namespace."""

    #: The flow temperature the buffer is kept at, in °C, and the tank's temperature, above its aim.
    FLOW_TEMPERATURE_IN_CELSIUS = 45.0
    TANK_TEMPERATURE_IN_CELSIUS = 62.0
    #: The buffer's heat capacity, in J/K, that of about 100 litres of water.
    BUFFER_CAPACITY_IN_JOULE_PER_KELVIN = 420_000.0

    @classmethod
    def controller_inputs(cls, buffer_in_celsius: float) -> Dict[str, float]:
        """Return the controller's inputs in the heating season for a buffer temperature and a warm tank."""
        names = GenericBoilerController
        return {
            names.WaterTemperatureInputFromWaterStorage: buffer_in_celsius,
            names.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_in_celsius,
            names.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius: buffer_in_celsius,
            names.WaterTemperatureInputFromDHWStorage: cls.TANK_TEMPERATURE_IN_CELSIUS,
            names.SpaceHeatingSupplyTemperatureSetInCelsius: cls.FLOW_TEMPERATURE_IN_CELSIUS,
            names.HeatingSeason: 1.0,
        }

    @staticmethod
    def controller() -> GenericBoilerController:
        """Return a modulating controller with hot-water preparation at 60 s per step."""
        config = GenericBoilerControllerConfig.preset_modulating("Controller").resolve(
            SizingContext(maximal_thermal_power_in_watt=13200.0, minimal_thermal_power_in_watt=2640.0)
        )
        config.with_domestic_hot_water_preparation = True
        return GenericBoilerController(SimulationParameters.one_day_only(2021, 60), config)

    @classmethod
    def lit_steps(cls, *, steps: int, load_in_watt: float) -> List[bool]:
        """Return per step of 60 s whether a gas burner burnt while a constant load empties the buffer.

        The controller reads the buffer's temperature at the start of the step, the boiler the controller's outputs.

        Args:
            steps: The number of steps.
            load_in_watt: The heat the house takes from the buffer, in W.
        """
        controller = cls.controller()
        config = GenericBoilerConfig.preset_condensing_gas("Boiler").resolve(
            SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1)
        )
        boiler = GenericBoiler(SimulationParameters.one_day_only(2021, 60), config)
        rigs: List[Tuple[Any, Any, Dict[str, Any]]] = [(part, *AllInputsRig.build(part)) for part in (controller, boiler)]
        buffer_in_celsius = cls.FLOW_TEMPERATURE_IN_CELSIUS
        lit = []
        for timestep in range(steps):
            commands = AllInputsRig.step(*rigs[0], cls.controller_inputs(buffer_in_celsius), timestep=timestep)
            heat = AllInputsRig.step(
                *rigs[1],
                {
                    **commands,
                    GenericBoiler.ControlSignal: commands[GenericBoilerController.ControlSignalToGenericBoiler],
                    GenericBoiler.WaterInputTemperatureSh: buffer_in_celsius,
                    GenericBoiler.WaterInputTemperatureDhw: cls.TANK_TEMPERATURE_IN_CELSIUS,
                },
                timestep=timestep,
            )
            for part, _, _ in rigs:
                part.i_save_state()
            lit.append(boiler.burner_state.is_lit)
            surplus_in_watt = heat[GenericBoiler.ThermalPowerGenerationSh] - load_in_watt
            buffer_in_celsius += surplus_in_watt * 60 / cls.BUFFER_CAPACITY_IN_JOULE_PER_KELVIN
        return lit


def test_a_gas_boiler_and_its_controller_light_seldom_at_a_small_load() -> None:
    """Catches a controller and a burner that agree on their own but together light every few minutes.

    The house takes 1 kW, less than half of the burner's minimal power, so the buffer sits at its set temperature and
    the controller asks for fire again and again. Every pause lasts 10 minutes, and since the buffer cools meanwhile,
    every burn lasts at least 6. Without the pause the burner would light every fourth or fifth minute.
    """
    lit = CoupledBoiler.lit_steps(steps=240, load_in_watt=1000.0)
    runs = [(is_lit, len(list(group))) for is_lit, group in itertools.groupby(lit)][1:-1]  # the first and last are cut off
    burns = [length for is_lit, length in runs if is_lit]
    pauses = [length for is_lit, length in runs if not is_lit]
    assert len(burns) >= 3
    assert min(burns) >= 6
    assert set(pauses) == {10}


def test_the_controller_switches_as_the_buffer_asks_from_the_first_step_on() -> None:
    """Catches a controller that holds its mode for a time of its own, or stays off at the start of a run."""
    controller = CoupledBoiler.controller()
    stsv, fakes = AllInputsRig.build(controller)
    modes = []
    for timestep, buffer_in_celsius in enumerate([35.0, 65.0, 35.0, 65.0]):
        outputs = AllInputsRig.step(controller, stsv, fakes, CoupledBoiler.controller_inputs(buffer_in_celsius), timestep=timestep)
        controller.i_save_state()
        modes.append(HeatingMode(int(outputs[GenericBoilerController.OperatingMode])))
    assert modes == [HeatingMode.SPACE_HEATING, HeatingMode.OFF] * 2

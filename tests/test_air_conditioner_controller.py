"""The air conditioner's controller: its two rules, its seasons, its memory and one solved step with the unit and the building."""

from typing import Any, ClassVar, Dict, List, Tuple

import pytest

from hisim import component as cp
from hisim.caching import CacheSettings
from hisim.components.air_conditioner import (
    AirConditioner,
    AirConditionerConfig,
    AirConditionerController,
    AirConditionerControllerConfig,
    AirConditionerControllerMode,
    AirConditionerControllerState,
    AirConditionerRatingPoint,
)
from hisim.components.building import Building
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_building_window_airing import AiredBuilding
from tests.test_energy_ports_hydrogen_and_chp import OneStep

Mode = AirConditionerControllerMode


class Rule:
    """The two rules at a full power that moves the air by 2 K, a minimum share of 0.4 and the standard times."""

    #: A unit at its minimum share that has run for exactly its minimum run time.
    RUNNING: ClassVar[Dict[str, float]] = {"power_share_before": 0.4, "seconds_since_change": 1800.0}
    #: A unit that has rested for exactly its minimum idle time.
    RESTED: ClassVar[Dict[str, float]] = {"power_share_before": 0.0, "seconds_since_change": 900.0}

    @staticmethod
    def next_share(excess_in_kelvin: float, **replaced: float) -> float:
        """Return the next share of a 60 s step, whose ramp changes the share by 1/30 per kelvin."""
        arguments: Dict[str, float] = {
            "excess_without_unit_in_kelvin": excess_in_kelvin,
            "full_power_effect_in_kelvin": 2.0,
            "minimum_power_share": 0.4,
            "minimum_runtime_in_seconds": 1800.0,
            "minimum_idle_time_in_seconds": 900.0,
            "hysteresis_in_kelvin": 1.0,
            "share_change_per_kelvin": 60.0 / 1800.0,
            **replaced,
        }
        return AirConditionerController.next_power_share(**arguments)

    @staticmethod
    def long_step(excess_in_kelvin: float, **replaced: float) -> Tuple[float, float]:
        """Return the share and the part of a long step."""
        arguments: Dict[str, float] = {
            "excess_without_unit_in_kelvin": excess_in_kelvin,
            "full_power_effect_in_kelvin": 2.0,
            "minimum_power_share": 0.4,
            "hysteresis_in_kelvin": 1.0,
            **replaced,
        }
        return AirConditionerController.part_load_signal_and_ratio(**arguments)


@pytest.mark.base
@pytest.mark.parametrize(
    ("excess_in_kelvin", "seconds_since_change", "expected"),
    [
        (0.1, 900.0, 0.4),  # rested long enough and on the wrong side: it starts at its minimum
        (3.0, 900.0, 0.4),  # also when far more is needed
        (0.0, 900.0, 0.0),  # exactly at the set temperature it stays off
        (3.0, 840.0, 0.0),  # one step short of its rest it stays off
    ],
)
def test_a_unit_that_is_off_starts_at_its_minimum_once_it_has_rested(
    excess_in_kelvin: float, seconds_since_change: float, expected: float
) -> None:
    """Covers the rows of an idle unit and the boundaries of both conditions."""
    assert Rule.next_share(excess_in_kelvin, power_share_before=0.0, seconds_since_change=seconds_since_change) == expected


@pytest.mark.base
@pytest.mark.parametrize(
    ("excess_in_kelvin", "replaced", "expected"),
    [
        (-0.21, {}, 0.0),  # at its minimum it would end 1.01 K beyond the set temperature
        (-0.2, {}, 0.4),  # exactly at the hysteresis it goes on
        (-0.21, {"seconds_since_change": 1740.0}, 0.4),  # one step short of its run time it goes on
        (-0.21, {"power_share_before": 0.6}, (0.6 - 0.21 / 30.0) / (1.0 + 2.0 / 30.0)),  # it ramps down before it stops
    ],
)
def test_a_running_unit_stops_from_its_minimum_after_its_run_time(
    excess_in_kelvin: float, replaced: Dict[str, float], expected: float
) -> None:
    """Covers the row that stops the unit and the boundary of each of its three conditions."""
    assert Rule.next_share(excess_in_kelvin, **{**Rule.RUNNING, **replaced}) == pytest.approx(expected, abs=1e-12)


@pytest.mark.base
@pytest.mark.parametrize("excess_in_kelvin", [0.9, 1.5, 1.9])
def test_the_ramp_is_solved_for_the_air_its_own_step_ends_with(excess_in_kelvin: float) -> None:
    """The change of the share is the ramp times the excess that is left at the end of the step, not the one without the unit."""
    share = Rule.next_share(excess_in_kelvin, power_share_before=0.6, seconds_since_change=60.0)
    assert share - 0.6 == pytest.approx((excess_in_kelvin - 2.0 * share) / 30.0)


@pytest.mark.base
@pytest.mark.parametrize(("excess_in_kelvin", "before", "expected"), [(40.0, 0.9, 1.0), (-5.0, 0.41, 0.4)])
def test_the_share_stays_between_the_minimum_and_full_power(excess_in_kelvin: float, before: float, expected: float) -> None:
    """A unit within its run time is limited to its minimum, one far from the set temperature to full power."""
    assert Rule.next_share(excess_in_kelvin, power_share_before=before, seconds_since_change=60.0) == expected


@pytest.mark.base
@pytest.mark.parametrize("share_change_per_kelvin", [1.0 / 30.0, 1.0 / 3.0, 2.0])
def test_the_ramp_settles_on_the_set_temperature_at_any_step_length(share_change_per_kelvin: float) -> None:
    """With 1.2 K to remove at 2 K of full power the share settles at 0.6 without overshooting, also in long steps."""
    shares = [0.4]
    for _ in range(400):
        shares.append(
            Rule.next_share(1.2, power_share_before=shares[-1], seconds_since_change=0.0, share_change_per_kelvin=share_change_per_kelvin)
        )
    assert shares == sorted(shares)
    assert shares[-1] == pytest.approx(0.6, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize(
    ("excess_in_kelvin", "replaced", "expected"),
    [
        (2.5, {}, (1.0, 1.0)),  # more than the unit can do
        (1.2, {}, (0.6, 1.0)),  # it modulates and ends at the set temperature
        (0.8, {}, (0.4, 1.0)),  # the minimum share just ends there
        (0.5, {}, (0.4, 1.0)),  # it would cycle: (0.5 + 0.5) / 2 is above the minimum, at which it runs all step
        (0.0, {}, (0.4, 0.25 / 0.4)),  # it cycles: the step ends 0.5 K beyond the set temperature
        (-0.4, {}, (0.4, 0.05 / 0.4)),
        (-0.5, {}, (0.0, 0.0)),  # the middle of the swing is reached without the unit
        (0.0, {"minimum_power_share": 0.8}, (0.8, 0.5)),  # its minimum takes the room 1.6 K, beyond the hysteresis
        (-0.79, {"minimum_power_share": 0.8}, (0.8, 0.005 / 0.8)),
        (-0.8, {"minimum_power_share": 0.8}, (0.0, 0.0)),
    ],
)
def test_a_long_step_ends_where_the_short_steps_hold_the_air(
    excess_in_kelvin: float, replaced: Dict[str, float], expected: Tuple[float, float]
) -> None:
    """At the set temperature while the unit modulates, in the middle of its swing while it cycles."""
    assert Rule.long_step(excess_in_kelvin, **replaced) == pytest.approx(expected)


class Decision:
    """One pass of the controller, set to 20 and 24 °C, for a unit of 2000 W and a room that moves by 1 K per 1000 W."""

    @staticmethod
    def controller(seconds_per_timestep: int = 60) -> OneStep:
        """Return the controller with its standard configuration and a fake source on every input."""
        return OneStep(
            AirConditionerController(
                SimulationParameters.one_day_only(2021, seconds_per_timestep), AirConditionerControllerConfig.preset_standard("Controller")
            )
        )

    @staticmethod
    def inputs(air_without_unit_in_celsius: float, is_heating_season: bool, **replaced: float) -> Dict[str, float]:
        """Return the inputs of a pass with that air, in °C, inside or outside the heating season."""
        return {
            AirConditionerController.TemperatureIndoorAirWithoutAirConditionerInCelsius: air_without_unit_in_celsius,
            AirConditionerController.IndoorAirResponseToHeatInKelvinPerWatt: 0.001,
            AirConditionerController.GreatestCoolingPowerInWatt: 2000.0,
            AirConditionerController.GreatestHeatingPowerInWatt: 2000.0,
            AirConditionerController.MinimumPowerShare: 0.4,
            AirConditionerController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            AirConditionerController.EffectiveSetCoolingTemperatureInCelsius: 24.0,
            AirConditionerController.HeatingSeason: float(is_heating_season),
            **replaced,
        }

    @classmethod
    def signal(cls, inputs: Dict[str, float], state: AirConditionerControllerState, seconds_per_timestep: int = 60) -> float:
        """Return the signal of one pass that starts from ``state``."""
        step = cls.controller(seconds_per_timestep)
        assert isinstance(step.component, AirConditionerController)
        step.component.state_at_step_start = state
        return step.run(inputs)[AirConditionerController.ModulatingPowerSignal]


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize(
    ("air_in_celsius", "is_heating_season", "expected_sign"),
    [(19.0, True, 1.0), (19.0, False, 0.0), (25.0, False, -1.0), (25.0, True, 0.0), (22.0, True, 0.0), (22.0, False, 0.0)],
)
def test_the_unit_heats_only_inside_the_heating_season_and_cools_only_outside_it(
    air_in_celsius: float, is_heating_season: bool, expected_sign: float, seconds_per_timestep: int
) -> None:
    """Heating mirrors cooling: one kelvin too cold in the season gives the signal one kelvin too warm gives outside it, reversed."""
    signal = Decision.signal(
        Decision.inputs(air_in_celsius, is_heating_season), Decision.controller().component.initial_state(), seconds_per_timestep  # type: ignore[attr-defined]
    )
    assert signal == pytest.approx(expected_sign * (0.5 if seconds_per_timestep == 900 else 0.4))


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize(("mode", "is_heating_season"), [(Mode.COOLING, True), (Mode.HEATING, False)])
def test_a_change_of_season_stops_the_unit_at_once(mode: Mode, is_heating_season: bool, seconds_per_timestep: int) -> None:
    """A unit that started one step ago stops, although the overlapping band, heating to 22 and cooling to 20 °C, would keep it on.

    The room is at 23 °C when the season starts and at 19 °C when it ends, so the new direction is not needed either.
    Catches a unit that keeps cooling against the heating until the room is back inside its band.
    """
    inputs = Decision.inputs(
        23.0 if is_heating_season else 19.0,
        is_heating_season,
        EffectiveSetHeatingTemperatureInCelsius=22.0,
        EffectiveSetCoolingTemperatureInCelsius=20.0,
    )
    assert Decision.signal(inputs, AirConditionerControllerState(mode, 0.7, 1.0, 60.0), seconds_per_timestep) == 0.0


@pytest.mark.base
@pytest.mark.parametrize(("set_temperature_in_celsius", "hysteresis_in_kelvin"), [(23.0, 1.0), (25.0, 1.5)])
def test_the_thermostat_and_the_configured_hysteresis_decide_when_it_switches(
    set_temperature_in_celsius: float, hysteresis_in_kelvin: float
) -> None:
    """It starts just above the set temperature, runs down to the hysteresis below it and stops beyond.

    The unit at its minimum takes 0.8 K off. Catches a controller that works with the default values whatever it is given.
    """
    config = AirConditionerControllerConfig(component_id=ComponentID(name="Controller"), hysteresis_in_kelvin=hysteresis_in_kelvin)
    rested = AirConditionerControllerState(Mode.OFF, 0.0, 0.0, 900.0)
    running = AirConditionerControllerState(Mode.COOLING, 0.4, 1.0, 1800.0)
    lowest_in_celsius = set_temperature_in_celsius - hysteresis_in_kelvin + 0.8
    signals = []
    for air_in_celsius, state in (
        (set_temperature_in_celsius, rested),
        (set_temperature_in_celsius + 0.1, rested),
        (lowest_in_celsius + 0.01, running),
        (lowest_in_celsius - 0.01, running),
    ):
        step = OneStep(AirConditionerController(SimulationParameters.one_day_only(2021, 60), config))
        assert isinstance(step.component, AirConditionerController)
        step.component.state_at_step_start = state
        inputs = Decision.inputs(air_in_celsius, False, EffectiveSetCoolingTemperatureInCelsius=set_temperature_in_celsius)
        signals.append(step.run(inputs)[AirConditionerController.ModulatingPowerSignal])
    assert signals == [0.0, -0.4, -0.4, 0.0]


@pytest.mark.base
def test_a_unit_that_stopped_for_the_season_rests_before_it_starts_the_other_way() -> None:
    """In the step of the change it is off although the new direction is needed, and 900 s after the stop it starts."""
    step = Decision.controller()
    controller = step.component
    assert isinstance(controller, AirConditionerController)
    controller.state_at_step_start = AirConditionerControllerState(Mode.COOLING, 0.7, 1.0, 60.0)
    signals = []
    for _ in range(17):
        signals.append(step.run(Decision.inputs(18.0, True))[AirConditionerController.ModulatingPowerSignal])
        controller.i_save_state()
    assert signals == [0.0] * 15 + [0.4] + [pytest.approx(0.4 + (2.0 - 2.0 * signals[-1]) / 30.0)]


@pytest.mark.base
def test_run_and_idle_times_hold_the_mode_for_exactly_their_length() -> None:
    """A unit whose room is warm for one step runs for 30 minutes, and rests for 15 although the room is warm again."""
    step = Decision.controller()
    assert isinstance(step.component, AirConditionerController)
    signals = []
    for timestep in range(47):
        air_in_celsius = 24.5 if timestep == 0 or timestep > 30 else 22.0
        signals.append(step.run(Decision.inputs(air_in_celsius, False), timestep)[AirConditionerController.ModulatingPowerSignal])
        step.component.i_save_state()
    assert [signal < 0.0 for signal in signals] == [True] * 30 + [False] * 15 + [True] * 2


@pytest.mark.base
@pytest.mark.parametrize("missing", ["GreatestHeatingPowerInWatt", "IndoorAirResponseToHeatInKelvinPerWatt"])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a_unit_without_effect_stays_off(missing: str, seconds_per_timestep: int) -> None:
    """A unit that cannot heat stays off in a cold room, and so does any unit before the first pass has told its values."""
    inputs = Decision.inputs(10.0, True, **{missing: 0.0})
    initial_state = Decision.controller().component.initial_state()  # type: ignore[attr-defined]
    assert Decision.signal(inputs, initial_state, seconds_per_timestep) == 0.0


@pytest.mark.base
def test_a_forced_pass_repeats_the_last_free_decision_and_the_step_keeps_it() -> None:
    """After a free pass that starts the unit, a forced pass in a cold room still publishes and commits the start."""
    step = Decision.controller()
    controller = step.component
    assert isinstance(controller, AirConditionerController)
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([controller, *step.sources.values()]))
    for air_in_celsius, force_convergence in ((25.0, False), (20.0, True)):
        for name, value in Decision.inputs(air_in_celsius, False).items():
            stsv.values[step.sources[name].global_index] = value
        controller.i_simulate(0, stsv, force_convergence)
        assert stsv.values[controller.operation_modulating_signal_channel.global_index] == -0.4
    controller.i_save_state()
    assert controller.state_at_step_start == AirConditionerControllerState(Mode.COOLING, 0.4, 1.0, 60.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("mode", "expected"), [(Mode.HEATING, 0.7), (Mode.COOLING, -0.7)]
)
def test_the_signal_carries_the_direction(mode: Mode, expected: float) -> None:
    """Positive for heating, negative for cooling."""
    assert AirConditionerController.signed_power_share(AirConditionerControllerState(mode, 0.7, 1.0, 60.0)) == expected


@pytest.mark.base
@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("hysteresis_in_kelvin", 0.0),
        ("hysteresis_in_kelvin", float("nan")),
        ("ramp_time_to_full_power_at_one_kelvin_s", 0.0),
        ("ramp_time_to_full_power_at_one_kelvin_s", float("inf")),
        ("minimum_runtime_s", -1.0),
        ("minimum_idle_time_s", float("nan")),
    ],
)
def test_a_controller_configuration_without_a_meaning_is_refused(field_name: str, value: float) -> None:
    """Each wrong value raises when the configuration is built, with a message that names its field."""
    with pytest.raises(ValueError, match=field_name):
        AirConditionerControllerConfig(component_id=ComponentID(name="Controller"), **{field_name: value})  # type: ignore[arg-type]


class SolvedStep:
    """One step of the controller, a unit of 2 kW and the snapshot's building, iterated in the simulator's order until it settles."""

    #: Passes after which the simulator would force the step.
    MOST_PASSES: ClassVar[int] = 10

    def __init__(self, state: AirConditionerControllerState, room_in_celsius: float, *, is_heating_season: bool = False) -> None:
        """Wire the three components at 900 s, with the controller's state and the room, in °C, at the start of the step."""
        aired = AiredBuilding(
            AiredBuilding.config(enable_opening_windows=False), room_in_celsius, room_in_celsius, has_air_conditioner=True
        )
        self.building = aired.building
        points = [AirConditionerRatingPoint(35.0, 2000.0, 3.75)]
        unit_config = AirConditionerConfig(
            component_id=ComponentID(name="AirConditioner"), cooling_points=points, heating_points=points, minimum_power_share=0.4
        )
        parameters = aired.building.my_simulation_parameters
        self.unit = AirConditioner(parameters, unit_config)
        self.controller = AirConditionerController(parameters, AirConditionerControllerConfig.preset_standard("AirConditionerController"))
        self.controller.state_at_step_start = state
        self.sources = aired.source_outputs
        for name in ("heat_removed_by_air_conditioner_channel", "heat_delivered_by_air_conditioner_channel"):
            del self.sources[name]
        outputs = {output.field_name: output for component in (self.building, self.unit, self.controller) for output in component.outputs}
        self.building.heat_removed_by_air_conditioner_channel.source_output = outputs[AirConditioner.HeatDrawnForCoolingInWatt]
        self.building.heat_delivered_by_air_conditioner_channel.source_output = outputs[AirConditioner.HeatDeliveredInWatt]
        by_input = {
            AirConditioner.OutdoorAirTemperature: self.sources["temperature_outside_channel"],
            AirConditionerController.EffectiveSetHeatingTemperatureInCelsius: self.sources["effective_set_heating_temperature_channel"],
            AirConditionerController.EffectiveSetCoolingTemperatureInCelsius: self.sources["effective_set_cooling_temperature_channel"],
            AirConditionerController.HeatingSeason: self.sources["heating_season_channel"],
        }
        for component_input in [*self.unit.inputs, *self.controller.inputs]:
            source = by_input.get(component_input.field_name) or outputs[component_input.field_name]
            component_input.source_output = source
            source.is_read = True
        held_values = {name: aired.stsv.values[source.global_index] for name, source in self.sources.items()}
        self.components: List[cp.Component] = [self.controller, self.unit, self.building]
        fft.add_global_index_of_components([*self.sources.values(), *self.components])
        self.held_values = {**held_values, "heating_season_channel": float(is_heating_season)}

    def settled(self, first_guess: float) -> Dict[str, float]:
        """Return every output of the settled step, whose first pass reads ``first_guess`` on every output of the three.

        Raises:
            AssertionError: If the step does not settle within :attr:`MOST_PASSES`.
        """
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*self.sources.values(), *self.components]))
        stsv.values[:] = [first_guess] * len(stsv.values)
        for name, source in self.sources.items():
            stsv.values[source.global_index] = self.held_values[name]
        # a share is a fraction, whatever else the pass starts from
        stsv.values[self.unit.minimum_power_share_channel.global_index] = min(1.0, max(0.01, first_guess))
        before: List[float] = []
        for _ in range(self.MOST_PASSES):
            for component in self.components:
                component.i_restore_state()
                component.i_simulate(AiredBuilding.TIMESTEP, stsv, False)
            now = list(stsv.values)
            if before and now == pytest.approx(before, rel=1e-12, abs=1e-9):
                return {output.field_name: stsv.values[output.global_index] for component in self.components for output in component.outputs}
            before = now
        raise AssertionError(f"The step did not settle within {self.MOST_PASSES} passes.")


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep_is_long", [False, True])
@pytest.mark.parametrize("state", [AirConditionerControllerState(Mode.OFF, 0.0, 0.0, 7200.0), AirConditionerControllerState(Mode.COOLING, 0.8, 1.0, 900.0)])
@pytest.mark.parametrize("room_in_celsius", [22.0, 24.0, 25.0, 25.5, 27.0])
def test_a_step_gives_one_result_from_every_starting_pass(
    room_in_celsius: float,
    state: AirConditionerControllerState,
    seconds_per_timestep_is_long: bool,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Started from zeros, from small and from absurdly large values, the passes of a step settle on the same outputs.

    Catches a condition that depends on whether the unit runs in the pass, which lets a step end in more than one way.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    step = SolvedStep(state, room_in_celsius)
    if not seconds_per_timestep_is_long:
        step.controller.my_simulation_parameters.part_load_above_seconds = 900
    results: List[Dict[str, Any]] = [step.settled(first_guess) for first_guess in (0.0, 0.5, 30.0, 3000.0)]
    for result in results[1:]:
        assert result == pytest.approx(results[0], rel=1e-9, abs=1e-6)
    air_in_celsius = results[0][Building.TemperatureIndoorAir]
    heat_in_watt = results[0][AirConditioner.ThermalPowerDelivered]
    assert air_in_celsius == pytest.approx(
        results[0][Building.TemperatureIndoorAirWithoutAirConditionerInCelsius]
        + results[0][Building.IndoorAirResponseToHeatInKelvinPerWatt] * heat_in_watt
    )


@pytest.mark.base
@pytest.mark.parametrize(("room_in_celsius", "is_heating_season"), [(27.0, False), (18.5, True)])
def test_a_long_step_that_modulates_ends_at_the_set_temperature(
    room_in_celsius: float, is_heating_season: bool, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the building's own response the unit lands the air on the set temperature in both directions."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    step = SolvedStep(AirConditionerControllerState(Mode.OFF, 0.0, 0.0, 7200.0), room_in_celsius, is_heating_season=is_heating_season)
    result = step.settled(0.0)
    signal = result[AirConditionerController.ModulatingPowerSignal]
    set_temperature_in_celsius = step.held_values[
        "effective_set_heating_temperature_channel" if is_heating_season else "effective_set_cooling_temperature_channel"
    ]
    assert 0.4 < abs(signal) < 1.0 and (signal > 0.0) == is_heating_season
    assert result[Building.TemperatureIndoorAir] == pytest.approx(set_temperature_in_celsius, abs=1e-9)

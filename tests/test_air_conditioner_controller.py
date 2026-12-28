"""The air conditioner's controller: when it starts and stops the unit, its passes within a step, and rooms it holds at temperature."""

import math
from typing import Any, ClassVar, Dict, List, Optional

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
)
from hisim.components.building import Building
from hisim.config import ComponentID, SizingContext
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.air_conditioner_rating import AirConditionerRatingPoint
from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveSecantMemory
from tests import functions_for_testing as fft
from tests.room_air_device import RoomAirDevice
from tests.test_building_window_airing import AiredBuilding
from tests.test_energy_ports_hydrogen_and_chp import OneStep

Mode = AirConditionerControllerMode

pytestmark = pytest.mark.base


def state_of(mode: Mode, power_share: float, part_load_ratio: float, seconds_since_change: float, integral: float = 0.0) -> AirConditionerControllerState:
    """Return the state at the end of the step before."""
    direction = {Mode.HEATING: 1, Mode.COOLING: -1, Mode.OFF: 0}[mode]
    return AirConditionerControllerState(power_share, part_load_ratio, seconds_since_change, integral, PiValveSecantMemory(active_mode=direction))


class Passes:
    """The passes of a step in a room whose air the test sets, with 20 and 24 °C as set temperatures and a smallest share of 0.4.

    ``error_in_kelvin`` is how far the air lies on the wrong side of the set temperature of the direction, so that one test serves
    heating and cooling.
    """

    MINIMUM_SHARE: ClassVar[float] = 0.4
    #: The smallest share of the direction the season does not ask for: a controller that reads it starts and stops elsewhere.
    SHARE_OF_THE_OTHER_DIRECTION: ClassVar[float] = 0.9

    def __init__(
        self, state: AirConditionerControllerState, is_heating_season: bool, seconds_per_timestep: int = 60, **minimum_times_in_s: float
    ) -> None:
        """Build the controller, with the given minimum times or the usual ones, and put it at the start of a step."""
        config = AirConditionerControllerConfig(component_id=ComponentID(name="Controller"), **minimum_times_in_s)
        self.rig = OneStep(AirConditionerController(SimulationParameters.one_day_only(2021, seconds_per_timestep), config))
        assert isinstance(self.rig.component, AirConditionerController)
        self.controller: AirConditionerController = self.rig.component
        self.controller.state_at_step_start = self.controller.state_of_last_free_pass = state
        self.is_heating_season = is_heating_season
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([self.controller, *self.rig.sources.values()]))
        self.timestep = 0

    def run(self, error_in_kelvin: float, force_convergence: bool = False, replaced: Optional[Dict[str, float]] = None) -> float:
        """Run one pass and return the unit's share, positive in the direction of the season.

        Args:
            error_in_kelvin: How far the air lies on the wrong side of the set temperature, in K.
            force_convergence: Whether the pass is forced.
            replaced: Inputs that differ, by name.
        """
        inputs = {
            AirConditionerController.TemperatureIndoorAir: 20.0 - error_in_kelvin if self.is_heating_season else 24.0 + error_in_kelvin,
            AirConditionerController.MinimumCoolingPowerShare: self.SHARE_OF_THE_OTHER_DIRECTION if self.is_heating_season else self.MINIMUM_SHARE,
            AirConditionerController.MinimumHeatingPowerShare: self.MINIMUM_SHARE if self.is_heating_season else self.SHARE_OF_THE_OTHER_DIRECTION,
            AirConditionerController.EffectiveSetHeatingTemperatureInCelsius: 20.0,
            AirConditionerController.EffectiveSetCoolingTemperatureInCelsius: 24.0,
            AirConditionerController.HeatingSeason: float(self.is_heating_season),
            **(replaced or {}),
        }
        for name, value in inputs.items():
            self.stsv.values[self.rig.sources[name].global_index] = value
        self.controller.i_simulate(self.timestep, self.stsv, force_convergence)
        signal = float(self.stsv.values[self.controller.operation_modulating_signal_channel.global_index])
        return signal if self.is_heating_season else -signal

    def settle(self, error_in_kelvin: float) -> float:
        """Run passes in a room that does not answer to the unit until the simulator would end the step; return the unit's share.

        The simulator compares the first pass with the values the step before ended with.
        """
        for _ in range(12):
            before = self.stsv.clone()
            share = self.run(error_in_kelvin)
            if self.stsv.is_close_enough_to_previous(before):
                return share
        raise AssertionError("The step did not settle within 12 passes.")

    @property
    def mean_share(self) -> float:
        """Return the unit's mean share over the step, the share times the part of the step it runs."""
        state = self.controller.state_of_last_free_pass
        return state.power_share * state.part_load_ratio

    def next_step(self) -> None:
        """Commit the step and begin the next."""
        self.controller.i_save_state()
        self.timestep += 1


@pytest.mark.parametrize(
    ("ran", "share_of_the_last_pass", "may_change", "demand", "expected"),
    [
        (False, 0.0, True, 0.4, 0.4),  # rested, and asked for as much as its smallest power
        (False, 0.0, True, 0.39, 0.0),  # asked for less
        (False, 0.0, False, 1.0, 0.0),  # not rested
        (False, 0.4, True, 0.0, 0.4),  # started in this step: the room it has moved does not stop it
        (True, 0.4, True, 0.0, 0.0),  # ran long enough, and even the smallest power is too much
        (True, 0.4, False, 0.0, 0.4),  # has to run on
        (True, 0.8, True, 0.0, 0.4),  # the room answers to 0.8, which says nothing about 0.4
        (True, 0.0, True, 1.0, 0.0),  # stopped in this step: the room that drifts back does not start it
        (True, 0.4, True, 0.01, 0.4),
        (True, 0.6, True, 0.9, 0.7),  # it follows the solver
    ],
)
def test_the_table_of_starting_and_stopping(ran: bool, share_of_the_last_pass: float, may_change: bool, demand: float, expected: float) -> None:
    """Covers every row, the boundary of each condition and the single change within a step."""
    share = AirConditionerController.next_power_share(
        demand=demand,
        solved_share=0.7 if demand > 0.4 else demand,
        minimum_power_share=0.4,
        ran_before_the_step=ran,
        share_of_the_last_pass=share_of_the_last_pass,
        may_change=may_change,
    )
    assert share == expected


@pytest.mark.parametrize("is_heating_season", [True, False])
class TestThePassesOfAShortStep:
    """Each row of the table over the passes of a step of 60 s, for heating and for cooling alike."""

    RESTED: ClassVar[AirConditionerControllerState] = state_of(Mode.OFF, 0.0, 0.0, 900.0)

    @staticmethod
    def running(is_heating_season: bool, share: float, seconds: float) -> AirConditionerControllerState:
        """Return a unit that has run for that long."""
        return state_of(Mode.HEATING if is_heating_season else Mode.COOLING, share, 1.0, seconds)

    def test_a_unit_starts_once_and_stays_on_for_the_step(self, is_heating_season: bool) -> None:
        """The first pass reads the room of the step before and decides nothing; the room that the start itself moves does not stop it."""
        passes = Passes(self.RESTED, is_heating_season)
        assert [passes.run(error) for error in (3.0, -0.15, -5.0, -5.0)] == [0.0, 0.4, 0.4, 0.4]

    def test_a_demand_below_the_smallest_share_does_not_start_it(self, is_heating_season: bool) -> None:
        """At 0.21 K on the right side the demand is 0.395."""
        passes = Passes(self.RESTED, is_heating_season)
        assert [passes.run(error) for error in (-0.21, -0.21, -0.21)] == [0.0, 0.0, 0.0]

    def test_the_idle_time_holds_it_off(self, is_heating_season: bool) -> None:
        """One step short of its rest."""
        passes = Passes(state_of(Mode.OFF, 0.0, 0.0, 840.0), is_heating_season)
        assert [passes.run(error) for error in (3.0, 3.0)] == [0.0, 0.0]
        passes.next_step()
        assert [passes.run(error) for error in (3.0, 3.0)] == [0.0, 0.4]

    def test_a_unit_stops_from_its_smallest_share_and_stays_off_for_the_step(self, is_heating_season: bool) -> None:
        """A whole half band on the right side it stops, and the room that drifts back does not start it."""
        passes = Passes(self.running(is_heating_season, 0.4, 1800.0), is_heating_season)
        assert [passes.run(error) for error in (-1.0, -1.0, 3.0, 3.0)] == [0.4, 0.0, 0.0, 0.0]

    def test_the_run_time_holds_it_on(self, is_heating_season: bool) -> None:
        """One step short of its run time it goes on at its smallest share."""
        passes = Passes(self.running(is_heating_season, 0.4, 1740.0), is_heating_season)
        assert [passes.run(error) for error in (-3.0, -3.0, -3.0)] == [0.4, 0.4, 0.4]

    def test_a_unit_at_high_power_goes_down_before_it_stops(self, is_heating_season: bool) -> None:
        """That the room asks for nothing at a share of 0.9 does not say that it does at 0.4.

        The solver first goes 0.3 of the way from 0.9 to the demand of 0. Half a kelvin on the right side asks for 0.25, and the line
        through both answers, -0.9 at 0.9 and -0.38 at 0.63, crosses zero at 0.433. The next answer leads below the smallest share.
        """
        passes = Passes(self.running(is_heating_season, 0.9, 1800.0), is_heating_season)
        shares = [passes.run(error) for error in (-1.0, -1.0, -0.5, -0.5, -1.0)]
        assert shares == pytest.approx([0.9, 0.63, 0.63 - 0.38 * 0.27 / 0.52, 0.4, 0.0])

    def test_a_cold_start_waits_for_the_first_room(self, is_heating_season: bool) -> None:
        """In the first pass of a run nothing has been published: no air temperature and no smallest share."""
        passes = Passes(self.RESTED, is_heating_season)
        passes.controller.state_at_step_start = passes.controller.state_of_last_free_pass = passes.controller.initial_state()
        nothing = {AirConditionerController.MinimumCoolingPowerShare: 0.0, AirConditionerController.MinimumHeatingPowerShare: 0.0}
        assert passes.run(4.0, replaced=nothing) == 0.0
        assert passes.run(0.5) == 0.4

    def test_a_forced_pass_repeats_the_last_free_decision_and_the_step_keeps_it(self, is_heating_season: bool) -> None:
        """Catches a forced pass that decides on its own, after which the next step would start from a state nobody published."""
        passes = Passes(self.RESTED, is_heating_season)
        shares = [passes.run(1.0), passes.run(1.0), passes.run(-4.0, force_convergence=True)]
        assert shares == [0.0, 0.4, 0.4]
        decided = passes.controller.state_of_last_free_pass
        passes.next_step()
        assert passes.controller.state_at_step_start == decided and decided.seconds_since_change == 60.0

    def test_a_unit_that_does_not_work_in_this_direction_stays_off(self, is_heating_season: bool) -> None:
        """A smallest share of 0 says so, and the integral part does not grow meanwhile, as it would in a room that asks for 0.75."""
        lacking = AirConditionerController.MinimumHeatingPowerShare if is_heating_season else AirConditionerController.MinimumCoolingPowerShare
        for seconds_per_timestep in (60, 900):
            passes = Passes(self.RESTED, is_heating_season, seconds_per_timestep)
            for _ in range(3):
                assert [passes.run(0.5, replaced={lacking: 0.0}) for _ in range(3)] == [0.0, 0.0, 0.0]
                passes.next_step()
            assert passes.controller.state_at_step_start.integral == 0.0

    @pytest.mark.parametrize(("minimum_runtime_s", "minimum_idle_time_s"), [(1800.0, 900.0), (600.0, 120.0), (0.0, 0.0)])
    def test_run_and_idle_times_hold_the_unit_for_exactly_their_length(
        self, is_heating_season: bool, minimum_runtime_s: float, minimum_idle_time_s: float
    ) -> None:
        """A room that needs the unit for one step gets it for the run time, and then not for the idle time although it needs it again.

        Without minimum times the unit still changes only once per step.
        """
        steps_on, steps_off = max(1, int(minimum_runtime_s) // 60), max(1, int(minimum_idle_time_s) // 60)
        passes = Passes(self.RESTED, is_heating_season, minimum_runtime_s=minimum_runtime_s, minimum_idle_time_s=minimum_idle_time_s)
        runs = []
        for timestep in range(steps_on + steps_off + 2):
            runs.append(passes.settle(2.0 if timestep == 0 or timestep > steps_on else -2.0) > 0.0)
            passes.next_step()
        assert runs == [True] * steps_on + [False] * steps_off + [True] * 2

    def test_a_unit_that_stopped_for_the_season_rests_before_it_starts_the_other_way(self, is_heating_season: bool) -> None:
        """In the step of the change it is off although the new direction is needed, and 900 s after the stop it starts."""
        passes = Passes(self.running(not is_heating_season, 0.7, 60.0), is_heating_season)
        shares = []
        for _ in range(16):
            shares.append(passes.settle(2.0))
            passes.next_step()
        assert shares == [0.0] * 15 + [0.4]

    @pytest.mark.parametrize(
        ("rested_in_s", "integral", "error_in_kelvin", "steps_off"),
        [
            (60.0, 0.0, 3.0, 14),  # its demand is 1 from the start, but it has to rest 14 steps more
            (900.0, -0.398, 0.5, 12),  # the demand starts at 0.352 and grows by 0.25 / 60 per step, to 0.402 in the 12th
        ],
    )
    def test_a_unit_starts_in_a_room_in_which_nothing_changes(
        self, is_heating_season: bool, rested_in_s: float, integral: float, error_in_kelvin: float, steps_off: int
    ) -> None:
        """Only the time and the integral part move from step to step.

        Catches a step that ends after its first pass, which decides nothing: the unit would then stay off for as long as the room stands still.
        """
        passes = Passes(self.RESTED, is_heating_season)
        passes.settle(error_in_kelvin)  # what the step before left behind
        start = state_of(Mode.OFF, 0.0, 0.0, rested_in_s)._replace(
            integral=integral, solver=PiValveSecantMemory(active_mode=1 if is_heating_season else -1)
        )
        passes.controller.state_at_step_start = passes.controller.state_of_last_free_pass = start
        passes.controller.publish(stsv=passes.stsv, state=start)
        shares = []
        for _ in range(steps_off + 1):
            shares.append(passes.settle(error_in_kelvin))
            passes.next_step()
        assert shares == [0.0] * steps_off + [0.4]


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize(
    ("state", "error_in_kelvin", "expected"),
    [
        (state_of(Mode.OFF, 0.0, 0.0, 7200.0), -2.0, {60: 0.0, 900: 0.0}),
        (state_of(Mode.HEATING, 0.4, 1.0, 3600.0), -2.0, {60: 0.0, 900: 0.0}),
        (state_of(Mode.HEATING, 0.4, 1.0, 900.0), -2.0, {60: 0.4, 900: 0.0}),  # within its run time
        (state_of(Mode.HEATING, 0.8, 1.0, 900.0), -0.4, {60: 0.4, 900: 0.3}),  # asked for 0.3, a step of 900 s gives it on average
        (state_of(Mode.OFF, 0.0, 0.0, 7200.0), 0.4, {60: 0.4, 900: 0.7}),  # it starts with its smallest share
    ],
)
def test_a_room_that_does_not_answer_to_the_unit_settles_the_step(
    state: AirConditionerControllerState, error_in_kelvin: float, expected: Dict[int, float], seconds_per_timestep: int
) -> None:
    """The air stays where it is whatever the unit does, as beside an open window or a much stronger device.

    Catches a unit that goes on because it takes the air for the effect of its own heat, and passes that never agree.
    """
    passes = Passes(state, True, seconds_per_timestep)
    passes.settle(error_in_kelvin)
    assert passes.mean_share == pytest.approx(expected[seconds_per_timestep], abs=1e-4)


@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize("value", [math.nan, 1.5, -0.1])
def test_a_smallest_share_outside_zero_to_one_stops_the_run(value: float, seconds_per_timestep: int) -> None:
    """Catches a comparison that takes a share without a meaning for a small one, so that the unit runs at any share."""
    passes = Passes(state_of(Mode.COOLING, 0.7, 1.0, 60.0), False, seconds_per_timestep)
    with pytest.raises(ValueError, match=f"Controller.*{value}"):
        passes.run(1.0, replaced={AirConditionerController.MinimumCoolingPowerShare: value})


@pytest.mark.parametrize(("seconds_per_timestep", "share_after_the_change"), [(60, 0.0), (3600, 1.0)])
@pytest.mark.parametrize("is_heating_season", [True, False])
def test_a_change_of_season_stops_the_unit_and_clears_the_integral_part(
    is_heating_season: bool, seconds_per_timestep: int, share_after_the_change: float
) -> None:
    """The unit ran the other way. In the first pass it is off; a short step then rests it, a long one serves the new direction.

    Catches a unit that cools against the heating for a pass, and an integral part of one season used in the other.
    """
    other = Mode.COOLING if is_heating_season else Mode.HEATING
    passes = Passes(state_of(other, 0.7, 1.0, 60.0, integral=0.9), is_heating_season, seconds_per_timestep)
    assert passes.run(3.0) == 0.0
    assert passes.controller.state_of_last_free_pass.integral == 0.0
    for _ in range(6):
        passes.run(3.0)
    assert passes.mean_share == share_after_the_change


def test_the_integral_part_changes_once_per_step() -> None:
    """Half a kelvin for one step of 60 s is a quarter of the band, a sixtieth of the integral time: 0.25 / 60, whatever the number of passes."""
    passes = Passes(state_of(Mode.OFF, 0.0, 0.0, 0.0), False)
    for _ in range(5):
        passes.run(0.5)
    assert passes.controller.state_of_last_free_pass.integral == pytest.approx(0.25 / 60.0)


@pytest.mark.parametrize(
    ("state", "change"),
    [
        (state_of(Mode.COOLING, 0.4, 1.0, 60.0), -1.0 / 60.0),  # has to run on, 2 K too cold: a whole band for a sixtieth of the time
        (state_of(Mode.OFF, 0.0, 0.0, 60.0), 0.0),  # already off, so less than nothing cannot be asked for
    ],
)
def test_the_integral_part_falls_while_a_unit_has_to_cool_a_cold_room(state: AirConditionerControllerState, change: float) -> None:
    """Catches an integral part that only grows between two runs, which keeps the room too cold on average."""
    passes = Passes(state, False)
    for _ in range(3):
        passes.run(-2.0)
    assert passes.controller.state_of_last_free_pass.integral == pytest.approx(change)


@pytest.mark.parametrize(("mode", "expected"), [(Mode.HEATING, 0.7), (Mode.COOLING, -0.7)])
def test_the_signal_carries_the_direction(mode: Mode, expected: float) -> None:
    """Positive for heating, negative for cooling."""
    assert AirConditionerController.signed_power_share(state_of(mode, 0.7, 1.0, 60.0)) == expected


@pytest.mark.parametrize("field_name", ["minimum_runtime_s", "minimum_idle_time_s"])
@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_a_controller_configuration_without_a_meaning_is_refused(field_name: str, value: float) -> None:
    """Each wrong value raises when the configuration is built, with a message that names its field."""
    with pytest.raises(ValueError, match=field_name):
        AirConditionerControllerConfig(component_id=ComponentID(name="Controller"), **{field_name: value})  # type: ignore[arg-type]


class CurvedRoom:
    """A room whose air answers to heat on a curve, with a second device in it that reacts to the air in the same step.

    The air lies up to 2 K beside the mass, the less per watt the more heat there is. The second device gives or takes 400 W per
    kelvin around a set temperature of its own. The unit has 3000 W. No constant number of kelvin per watt describes this room.
    """

    HEAT_CAPACITY_IN_JOULE_PER_KELVIN: ClassVar[float] = 2.0e7
    SECOND_DEVICE_IN_WATT_PER_KELVIN: ClassVar[float] = 400.0
    #: The passes after which the simulator forces a step.
    MOST_PASSES: ClassVar[int] = 12

    def __init__(self, is_heating_season: bool, seconds_per_timestep: int, load_in_watt: float) -> None:
        """Put a rested unit into a room 1 K on the wrong side.

        Args:
            is_heating_season: Whether the unit heats; it cools otherwise.
            seconds_per_timestep: The length of the step.
            load_in_watt: The heat the room loses, or gains, to the outside.
        """
        self.passes = Passes(state_of(Mode.OFF, 0.0, 0.0, 7200.0), is_heating_season, seconds_per_timestep)
        self.seconds_per_timestep = seconds_per_timestep
        self.load_in_watt = load_in_watt
        self.mass_error_in_kelvin = 1.0
        self.net_load_in_watt = 0.0
        #: The air's error and the controller's outputs of the last pass; the first pass of a step is compared with the step before.
        self.last_values: List[float] = []

    def air_after(self, unit_in_watt: float, air_in_pass_before_in_kelvin: float) -> float:
        """Return how far the air lies on the wrong side in a pass, in K; heat and cold count towards the unit's direction."""
        second_in_watt = self.SECOND_DEVICE_IN_WATT_PER_KELVIN * (air_in_pass_before_in_kelvin - 0.3)
        self.net_load_in_watt = self.load_in_watt - unit_in_watt - second_in_watt
        return self.mass_error_in_kelvin + 2.0 * math.tanh(self.net_load_in_watt / 3000.0)

    def step(self) -> float:
        """Iterate one step until nothing moves, as the simulator does, and return the air's error at its end, in K."""
        error = self.air_after(3000.0 * self.passes.mean_share, self.mass_error_in_kelvin)
        controller = self.passes.controller
        for _ in range(self.MOST_PASSES):
            self.passes.run(error)
            error = self.air_after(3000.0 * self.passes.mean_share, error)
            values = [error, *(float(self.passes.stsv.values[output.global_index]) for output in controller.outputs)]
            values_before, self.last_values = self.last_values, values
            if values_before and values == pytest.approx(values_before, rel=0.0, abs=2e-3):
                break
        else:
            raise AssertionError(f"The step did not settle within {self.MOST_PASSES} passes.")
        self.mass_error_in_kelvin += self.net_load_in_watt * self.seconds_per_timestep / self.HEAT_CAPACITY_IN_JOULE_PER_KELVIN
        self.passes.next_step()
        return error


@pytest.mark.parametrize("is_heating_season", [True, False])
@pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
@pytest.mark.parametrize("load_in_watt", [600.0, 2000.0], ids=["it cycles", "it modulates"])
def test_a_room_that_is_not_linear_is_held_at_the_set_temperature(is_heating_season: bool, seconds_per_timestep: int, load_in_watt: float) -> None:
    """Over the last two of six days the air is at the set temperature on average, although no kelvin per watt describes the room.

    Catches a controller that works out the power from what it takes for a property of the room.
    """
    room = CurvedRoom(is_heating_season, seconds_per_timestep, load_in_watt)
    steps_per_day = 86400 // seconds_per_timestep
    errors = [room.step() for _ in range(6 * steps_per_day)][-2 * steps_per_day:]
    assert abs(sum(errors) / len(errors)) < 0.05
    assert max(abs(error) for error in errors) < 1.5


class SolvedStep:
    """A step of the controller, a unit and the snapshot's building, iterated in the simulator's order until it settles."""

    #: The passes a step may take here; the simulator forces the 13th.
    MOST_PASSES: ClassVar[int] = 10

    def __init__(
        self,
        state: AirConditionerControllerState,
        room_in_celsius: float,
        *,
        is_heating_season: bool = False,
    ) -> None:
        """Wire the three components at 900 s, with a unit that cools with 2000 W and heats with 2500 W.

        Args:
            state: The controller's state at the start of the step.
            room_in_celsius: The room air and the thermal mass at the start of the step, in °C.
            is_heating_season: Whether the step lies in the heating season.
        """
        aired = AiredBuilding(
            AiredBuilding.config(enable_opening_windows=False),
            room_in_celsius,
            room_in_celsius,
        )
        self.building = aired.building
        unit_config = AirConditionerConfig(
            component_id=ComponentID(name="AirConditioner"),
            cooling_points=[AirConditionerRatingPoint(35.0, 2000.0, 3.75)],
            heating_points=[AirConditionerRatingPoint(7.0, 2500.0, 3.75)],
            minimum_cooling_power_share=0.4,
            minimum_heating_power_share=0.3,
        ).resolve(SizingContext())
        parameters = aired.building.my_simulation_parameters
        self.unit = AirConditioner(parameters, unit_config)
        self.controller = AirConditionerController(parameters, AirConditionerControllerConfig.preset_standard("AirConditionerController"))
        self.controller.state_at_step_start = state
        self.steps_before = 0
        self.sources = aired.source_outputs
        RoomAirDevice.wire(self.building, self.unit)
        outputs = {output.field_name: output for component in (self.building, self.unit, self.controller) for output in component.outputs}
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
        """Return every output of the settled step, whose first pass reads ``first_guess`` on the outputs of the three.

        Raises:
            AssertionError: If the step does not settle within :attr:`MOST_PASSES`.
        """
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*self.sources.values(), *self.components]))
        stsv.values[:] = [first_guess] * len(stsv.values)
        for name, source in self.sources.items():
            stsv.values[source.global_index] = self.held_values[name]
        stsv.values[self.unit.minimum_cooling_power_share_channel.global_index] = self.unit.minimum_cooling_power_share
        stsv.values[self.unit.minimum_heating_power_share_channel.global_index] = self.unit.minimum_heating_power_share
        self.controller.state_of_last_free_pass = self.controller.state_at_step_start  # nothing left from an earlier first guess
        before: List[float] = []
        for _ in range(self.MOST_PASSES):
            for component in self.components:
                component.i_restore_state()
                # The profiles hold for one step only, so the building repeats it; the controller has to see the steps pass.
                component.i_simulate(self.steps_before if component is self.controller else AiredBuilding.TIMESTEP, stsv, False)
            now = list(stsv.values)
            if before and now == pytest.approx(before, rel=1e-12, abs=1e-9):
                return {output.field_name: stsv.values[output.global_index] for component in self.components for output in component.outputs}
            before = now
        raise AssertionError(f"The step did not settle within {self.MOST_PASSES} passes.")

    def simulated_steps(self, count: int) -> List[Dict[str, float]]:
        """Return the outputs of that many settled steps under the same conditions, each starting where the one before ended."""
        steps = []
        for _ in range(count):
            steps.append(self.settled(0.0))
            for component in self.components:
                component.i_save_state()
            self.steps_before += 1
        return steps


@pytest.mark.parametrize("seconds_per_timestep_is_long", [False, True])
@pytest.mark.parametrize("state", [state_of(Mode.OFF, 0.0, 0.0, 7200.0), state_of(Mode.COOLING, 0.8, 1.0, 900.0)])
@pytest.mark.parametrize("room_in_celsius", [22.0, 24.0, 25.0, 25.5, 27.0])
def test_a_step_gives_one_result_from_every_starting_pass(
    room_in_celsius: float,
    state: AirConditionerControllerState,
    seconds_per_timestep_is_long: bool,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Started from zeros, from small and from absurdly large values, the passes of a step settle on the same outputs.

    Catches a decision on what the outputs held before the step, which lets a step end in more than one way.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    step = SolvedStep(state, room_in_celsius)
    if not seconds_per_timestep_is_long:
        step.controller.my_simulation_parameters.part_load_above_seconds = 900
    results: List[Dict[str, Any]] = [step.settled(first_guess) for first_guess in (0.0, 0.5, 30.0, 3000.0)]
    for result in results[1:]:
        assert result == pytest.approx(results[0], rel=1e-9, abs=1e-6)


@pytest.mark.parametrize(
    ("room_in_celsius", "is_heating_season", "set_temperature_name"),
    [(27.0, False, "effective_set_cooling_temperature_channel"), (18.5, True, "effective_set_heating_temperature_channel")],
)
def test_a_long_step_ends_where_the_room_asks_for_what_the_unit_gives(
    room_in_celsius: float, is_heating_season: bool, set_temperature_name: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the building's own answer the mean share is what the law asks for at the air the step ends with, in both directions.

    Catches a solver that stops early, or that solves for another air than the building ends the step with.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    step = SolvedStep(state_of(Mode.OFF, 0.0, 0.0, 7200.0), room_in_celsius, is_heating_season=is_heating_season)
    result = step.settled(0.0)
    error_in_kelvin = result[Building.TemperatureIndoorAir] - step.held_values[set_temperature_name]
    asked = PiThermostatValve().target_opening(error_in_kelvin=-error_in_kelvin if is_heating_season else error_in_kelvin, integral=0.0)
    signal = result[AirConditionerController.ModulatingPowerSignal]
    assert (signal > 0.0) == is_heating_season and 0.0 < asked < 1.0
    assert abs(signal) * result[AirConditionerController.RequestedPartLoadRatio] == pytest.approx(asked, abs=1e-4)


@pytest.mark.parametrize("runs_part_load", [False, True])
@pytest.mark.parametrize(
    ("is_heating_season", "outside_in_celsius", "set_temperature_name"),
    [(False, 29.0, "effective_set_cooling_temperature_channel"), (True, 5.0, "effective_set_heating_temperature_channel")],
)
def test_over_days_a_unit_that_modulates_holds_the_set_temperature_without_a_stop(
    is_heating_season: bool, outside_in_celsius: float, set_temperature_name: str, runs_part_load: bool, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four days of the same weather: the unit settles on a power that keeps the air at the set temperature.

    Until the walls have reached that temperature the load may lie below the smallest share, so only the last two days run through.
    Catches an oscillation from step to step and a droop that grows with the load, which no single step shows.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))
    step = SolvedStep(state_of(Mode.OFF, 0.0, 0.0, 7200.0), 22.0, is_heating_season=is_heating_season)
    if not runs_part_load:
        step.controller.my_simulation_parameters.part_load_above_seconds = 900
    step.held_values["temperature_outside_channel"] = outside_in_celsius
    steps = step.simulated_steps(4 * 96)
    signals = [outputs[AirConditionerController.ModulatingPowerSignal] for outputs in steps]
    runs = [signal != 0.0 for signal in signals]
    assert all(runs[-192:])
    # The solver holds a share that would move by less than 1e-4, which leaves the air up to 2 K times that beside its set temperature.
    assert 0.4 < abs(signals[-1]) < 1.0 and signals[-1] == pytest.approx(signals[-20], abs=2e-4)
    for outputs in steps[-20:]:
        assert outputs[Building.TemperatureIndoorAir] == pytest.approx(step.held_values[set_temperature_name], abs=2e-4)

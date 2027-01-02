"""The window controller: when the occupants open the windows of a building, and for how much of a step."""

import math
from typing import Any, Dict, List, Optional

import pytest
from dataclasses_json.undefined import UndefinedParameterError

from hisim import component as cp
from hisim.component import SingleTimeStepValues
from hisim.components.window_controller import WindowController, WindowControllerConfig, WindowControllerState
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Occupants:
    """The controller alone, reading whatever a test writes: at first a 26 °C room on a day outside the heating season, 14 °C outside."""

    def __init__(self, name: str = "WindowController", seconds_per_timestep: int = 900) -> None:
        """Build the controller and wire each of its inputs to a value of its own."""
        self.controller = WindowController(
            SimulationParameters.one_day_only(2021, seconds_per_timestep),
            WindowControllerConfig.preset_standard(name),
        )
        self.sources = {}
        for item in self.controller.inputs:
            source = cp.ComponentOutput("Source", item.field_name, item.loadtype, item.unit, component_id=ComponentID(name="Source"))
            item.source_output = source
            self.sources[item.field_name] = source
        fft.add_global_index_of_components([*self.sources.values(), self.controller])
        self.stsv = SingleTimeStepValues(fft.get_number_of_outputs([*self.sources.values(), self.controller]))
        self.timestep = 0
        self.read(
            TemperatureIndoorAir=26.0,
            TemperatureIndoorAirAtStartOfStepInCelsius=26.0,
            TemperatureOutside=14.0,
            EffectiveSetHeatingTemperatureInCelsius=20.0,
            EffectiveSetCoolingTemperatureInCelsius=25.0,
        )

    def read(self, **values: float) -> None:
        """Write what the controller reads on the named inputs."""
        for name, value in values.items():
            self.stsv.values[self.sources[name].global_index] = value

    def decide(self, force_convergence: bool = False) -> Dict[str, float]:
        """Run one pass and return the outputs."""
        self.controller.i_restore_state()
        self.controller.i_simulate(self.timestep, self.stsv, force_convergence)
        return {output.field_name: self.stsv.values[output.global_index] for output in self.controller.outputs}

    def next_step(self) -> None:
        """End the step."""
        self.controller.i_save_state()
        self.timestep += 1


def test_the_preset_airs_a_warm_room() -> None:
    """The preset names the controller and opens the windows of a 26 °C room with 14 °C outside."""
    occupants = Occupants(name="Upstairs")
    assert occupants.controller.component_name == "Upstairs"
    expected_share = 0.25 * (26.0 - 22.0) / (26.0 - 14.0)
    assert occupants.decide() == {
        WindowController.WindowOpenShareOfStep: pytest.approx(expected_share),
        WindowController.OpenWindow: 1.0,
    }


@pytest.mark.parametrize("closing_temperature_in_celsius", [math.nan, math.inf, -math.inf, -10.0, 100.0, True, "22", 10**400])
def test_a_closing_temperature_outside_the_plausible_finite_range_is_refused(closing_temperature_in_celsius: Any) -> None:
    """An impossible, non-numeric, overflowing, or non-finite closing temperature is refused on construction, reassignment, and from_dict."""
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite temperature between"):
        WindowControllerConfig(ComponentID(name="WindowController"), window_closing_temperature_in_celsius=closing_temperature_in_celsius)
    config = WindowControllerConfig.preset_standard("WindowController")
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite temperature between"):
        config.window_closing_temperature_in_celsius = closing_temperature_in_celsius
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite temperature between"):
        WindowControllerConfig.from_dict(
            {"component_id": {"name": "WindowController"}, "window_closing_temperature_in_celsius": closing_temperature_in_celsius}
        )


@pytest.mark.parametrize("boundary_in_celsius", [0.0, 50.0])
def test_closing_temperature_range_boundaries_are_accepted(boundary_in_celsius: float) -> None:
    """The inclusive 0 °C and 50 °C range boundaries are accepted by construction and from_dict alike."""
    direct = WindowControllerConfig(ComponentID(name="WindowController"), window_closing_temperature_in_celsius=boundary_in_celsius)
    decoded = WindowControllerConfig.from_dict(
        {"component_id": {"name": "WindowController"}, "window_closing_temperature_in_celsius": boundary_in_celsius}
    )
    assert direct.window_closing_temperature_in_celsius == boundary_in_celsius
    assert decoded.window_closing_temperature_in_celsius == boundary_in_celsius


def test_from_dict_refuses_unknown_keys() -> None:
    """A stray key in a serialized window-controller configuration is refused instead of dropped."""
    with pytest.raises(UndefinedParameterError):
        WindowControllerConfig.from_dict({"component_id": {"name": "WindowController"}, "unknown_field": 1.0})


@pytest.mark.parametrize(
    ("warmest_heating_set_temperature_in_celsius", "expected_in_celsius"), [(20.0, 22.0), (21.0, 22.0), (24.0, 25.0), (None, 22.0)]
)
def test_the_aired_temperature_stays_above_the_heating(
    warmest_heating_set_temperature_in_celsius: Optional[float], expected_in_celsius: float
) -> None:
    """With a 22 °C closing temperature a house heated to 24 °C is aired down to 25 °C in the heating season and to 22 °C outside it."""
    config = WindowControllerConfig.preset_standard("WindowController")
    assert config.aired_temperature_in_celsius(warmest_heating_set_temperature_in_celsius) == expected_in_celsius


def test_the_highest_set_temperature_of_the_season_is_remembered() -> None:
    """A night setback does not lower it, a raise lifts it until the season ends, and the next season starts anew."""
    warmest: Optional[float] = None
    seen: List[Optional[float]] = []
    for is_heating_season, set_temperature_in_celsius in [(True, 20.0), (True, 16.0), (True, 22.0), (True, 20.0), (False, 20.0), (True, 20.0)]:
        warmest = WindowController.warmest_heating_set_temperature_in_celsius(
            is_heating_season=is_heating_season, set_heating_temperature_in_celsius=set_temperature_in_celsius, warmest_before_in_celsius=warmest
        )
        seen.append(warmest)
    assert seen == [20.0, 20.0, 22.0, 22.0, None, 20.0]


@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius", "expected"),
    [
        (25.5, 18.0, True),
        (25.0, 18.0, False),
        (25.0 + 1e-12, 18.0, False),
        (25.005, 18.0, False),
        (25.02, 18.0, True),
        (25.5, 26.0, False),
        (24.0, 18.0, False),
    ],
)
def test_the_windows_open_only_clearly_above_the_cooling_set_temperature(
    indoor_in_celsius: float, outside_in_celsius: float, expected: bool
) -> None:
    """With a 22 °C closing temperature and a 25 °C cooling set temperature outside the heating season: aired above 25.01 °C with a cooler outside only.

    The rows near 25 °C are absolute temperatures, not multiples of the margin, so a margin shrunk toward the
    simulator's convergence tolerance of 1e-4 K, which would let float noise flip the windows again, fails the test.
    """
    assert (
        WindowController.occupants_have_the_windows_open(
            windows_were_open=False,
            a_device_may_cool=False,
            aired_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=25.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=outside_in_celsius,
        )
        is expected
    )


def test_the_windows_stay_shut_on_a_day_a_device_may_cool() -> None:
    """A room above its 25 °C cooling set temperature, even with windows already open and 10 °C outside, is left to the cooling device."""
    assert not WindowController.occupants_have_the_windows_open(
        windows_were_open=True,
        a_device_may_cool=True,
        aired_temperature_in_celsius=22.0,
        set_cooling_temperature_in_celsius=25.0,
        indoor_air_temperature_in_celsius=25.5,
        outside_temperature_in_celsius=10.0,
    )


@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius", "expected"),
    [(21.0, 18.0, True), (22.0, 22.0, False), (22.0, 23.0, False)],
)
def test_windows_left_open_stay_open_while_the_outside_is_cooler(
    indoor_in_celsius: float, outside_in_celsius: float, expected: bool
) -> None:
    """Windows the previous step left open stay open below the 25 °C cooling set temperature, with a cooler outside only.

    Catches: a rule that shuts the windows once airing has brought the air below the opening threshold.
    """
    assert (
        WindowController.occupants_have_the_windows_open(
            windows_were_open=True,
            a_device_may_cool=False,
            aired_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=25.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=outside_in_celsius,
        )
        is expected
    )


@pytest.mark.parametrize(("indoor_in_celsius", "expected"), [(21.96, False), (22.06, True), (30.0, True)])
def test_the_windows_open_too_when_the_cooling_set_temperature_is_below_the_closing_temperature(indoor_in_celsius: float, expected: bool) -> None:
    """A room that should be at 21 °C is aired on a cool night from 0.01 K above the 22 °C the occupants air down to.

    Catches: windows that stay shut in an overheated house because its cooling set temperature is low.
    """
    assert (
        WindowController.occupants_have_the_windows_open(
            windows_were_open=False,
            a_device_may_cool=False,
            aired_temperature_in_celsius=22.0,
            set_cooling_temperature_in_celsius=21.0,
            indoor_air_temperature_in_celsius=indoor_in_celsius,
            outside_temperature_in_celsius=10.0,
        )
        is expected
    )


@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius", "integral_start", "seconds_per_timestep", "expected_share", "expected_integral"),
    [
        (26.0, 14.0, 0.0, 900, 0.25 / 3.0, 1.0 / 3.0),
        (26.0, 14.0, 0.0, 60, 0.25 / 3.0, (60.0 / 900.0) / 3.0),
        (26.0, 14.0, 0.0, 3600, 0.25 / 3.0, 1.0 / 3.0),
        (22.0, 14.0, 0.4, 900, 0.4, 0.4),
        (26.0, 24.0, 0.3, 900, 1.0, 0.3),  # outside >= target opens fully and holds prior integral (anti-windup)
        (26.0, 22.0, 0.0, 900, 1.0, 0.0),
        (21.0, 14.0, 0.0, 900, 0.0, 0.0),
        (26.0, 26.0, 0.5, 900, 0.0, 0.0),
        (26.0, 28.0, 0.5, 900, 0.0, 0.0),
        (26.0, 14.0, 0.95, 900, 1.0, 0.95),  # anti-windup holds integral at upper saturation
        (21.0, 10.0, 0.05, 900, 0.05 - 0.25 / 11.0, 0.0),  # negative next_integral clamps to 0.0
        (27.0, 10.0, 0.9, 900, 0.9 + 0.25 * (5.0 / 17.0), 1.0),  # next_integral above 1 clamps to 1.0
        (22.0 + 1e-6, 14.0, 0.0, 900, 0.0, 0.0),  # below CLOSED_THRESHOLD snaps closed
    ],
)
def test_the_opening_step_on_hand_numbers(
    indoor_in_celsius: float,
    outside_in_celsius: float,
    integral_start: float,
    seconds_per_timestep: int,
    expected_share: float,
    expected_integral: float,
) -> None:
    """Toward 22 °C the PI law modulates smoothly, saturates to 1 when outside >= target, shuts when outside >= room, and avoids windup."""
    share, next_integral = WindowController.window_opening_step(
        indoor_air_temperature_in_celsius=indoor_in_celsius,
        outside_temperature_in_celsius=outside_in_celsius,
        aired_temperature_in_celsius=22.0,
        integral_bias_at_step_start=integral_start,
        seconds_per_timestep=seconds_per_timestep,
    )
    assert share == pytest.approx(expected_share, rel=1e-14)
    assert next_integral == pytest.approx(expected_integral, rel=1e-14)


@pytest.mark.parametrize(
    ("indoor_in_celsius", "outside_in_celsius"),
    [
        (math.nan, 14.0),
        (math.nan, 23.0),
        (math.inf, 14.0),
        (math.inf, 23.0),
        (-math.inf, 14.0),
        (26.0, math.nan),
        (26.0, math.inf),
        (26.0, -math.inf),
        (math.inf, math.inf),
    ],
)
def test_non_finite_room_temperatures_propagate_nan_instead_of_clamping_to_zero(
    indoor_in_celsius: float, outside_in_celsius: float
) -> None:
    """Every non-finite room or outside temperature yields NaN instead of clamping to a finite share."""
    share, next_integral = WindowController.window_opening_step(
        indoor_air_temperature_in_celsius=indoor_in_celsius,
        outside_temperature_in_celsius=outside_in_celsius,
        aired_temperature_in_celsius=22.0,
        integral_bias_at_step_start=0.5,
        seconds_per_timestep=900,
    )
    assert math.isnan(share)
    assert math.isnan(next_integral)


@pytest.mark.parametrize(
    ("input_name", "bad_value"),
    [
        (WindowController.TemperatureOutside, math.nan),
        (WindowController.TemperatureOutside, math.inf),
        (WindowController.TemperatureIndoorAirAtStartOfStepInCelsius, math.nan),
        (WindowController.TemperatureIndoorAirAtStartOfStepInCelsius, -math.inf),
        (WindowController.TemperatureIndoorAir, math.nan),
        (WindowController.EffectiveSetCoolingTemperatureInCelsius, math.nan),
        (WindowController.EffectiveSetHeatingTemperatureInCelsius, math.inf),
        (WindowController.HeatingSeason, math.nan),
        (WindowController.RoomsHaveACoolingDevice, math.nan),
    ],
)
def test_decide_refuses_non_finite_inputs(input_name: str, bad_value: float) -> None:
    """Non-finite inputs to decide() raise ValueError rather than silently returning shut windows."""
    occupants = Occupants()
    occupants.read(**{input_name: bad_value})
    with pytest.raises(ValueError, match="non-finite input"):
        occupants.decide()


def test_window_controller_state_enforces_its_invariants() -> None:
    """WindowControllerState refuses out-of-range shares, nonzero integral while shut, and non-finite memory in __new__ and _replace."""
    valid = WindowControllerState(open_share_of_step=0.25, integral_bias=0.1, warmest_heating_set_temperature_in_celsius=20.0)
    assert valid.windows_are_open is True
    assert WindowControllerState().windows_are_open is False
    for bad_kwargs in (
        {"open_share_of_step": -0.1},
        {"open_share_of_step": 1.1},
        {"open_share_of_step": math.nan},
        {"open_share_of_step": True},
        {"open_share_of_step": 0.5, "integral_bias": -0.1},
        {"open_share_of_step": 0.5, "integral_bias": 1.1},
        {"open_share_of_step": 0.5, "integral_bias": math.nan},
        {"open_share_of_step": 0.0, "integral_bias": 0.2},
        {"open_share_of_step": 0.5, "warmest_heating_set_temperature_in_celsius": math.nan},
        {"open_share_of_step": 0.5, "warmest_heating_set_temperature_in_celsius": math.inf},
    ):
        with pytest.raises(ValueError):
            WindowControllerState(**bad_kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        valid._replace(open_share_of_step=0.0)
    with pytest.raises(ValueError):
        valid._replace(integral_bias=1.5)


def test_a_warm_room_is_aired_and_a_cool_room_stays_shut() -> None:
    """The controller publishes a positive share and OpenWindow=1 for a 26 °C room, and 0 for a 24 °C room."""
    occupants = Occupants()
    warm = occupants.decide()
    assert 0.0 < warm[WindowController.WindowOpenShareOfStep] < 1.0
    assert warm[WindowController.OpenWindow] == 1.0
    occupants.read(TemperatureIndoorAirAtStartOfStepInCelsius=24.0, TemperatureIndoorAir=24.0)
    assert occupants.decide() == {WindowController.WindowOpenShareOfStep: 0.0, WindowController.OpenWindow: 0.0}


@pytest.mark.parametrize(("heating_season", "rooms_have_a_cooling_device", "is_aired"), [(0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 1.0), (1.0, 1.0, 1.0)])
def test_a_cooling_device_keeps_the_windows_shut_outside_the_heating_season(
    heating_season: float, rooms_have_a_cooling_device: float, is_aired: float
) -> None:
    """In the season such a device rests, and the occupants air as in any house."""
    occupants = Occupants()
    occupants.read(HeatingSeason=heating_season, RoomsHaveACoolingDevice=rooms_have_a_cooling_device)
    assert occupants.decide()[WindowController.OpenWindow] == is_aired


def test_windows_stay_open_into_the_next_step_while_they_are_needed() -> None:
    """After an airing step the windows hold their integral bias at 22 °C; once cooled enough to shut, they stay shut below 25 °C."""
    occupants = Occupants()
    occupants.decide()
    occupants.next_step()
    occupants.read(TemperatureIndoorAirAtStartOfStepInCelsius=22.0, TemperatureIndoorAir=22.0)
    held = occupants.decide()
    assert held[WindowController.OpenWindow] == 1.0
    assert held[WindowController.WindowOpenShareOfStep] == pytest.approx(1.0 / 3.0)
    # Cool the room well below 22 °C so the controller winds down and shuts the windows.
    occupants.read(TemperatureIndoorAir=15.0)
    assert occupants.decide() == {WindowController.WindowOpenShareOfStep: 0.0, WindowController.OpenWindow: 0.0}
    occupants.next_step()
    occupants.read(TemperatureIndoorAirAtStartOfStepInCelsius=24.0, TemperatureIndoorAir=24.0)
    assert occupants.decide()[WindowController.OpenWindow] == 0.0


def test_the_heat_stored_by_the_energy_manager_stays_in_the_house_for_the_season() -> None:
    """After a raise to 24 °C the occupants air down to 25 °C only, also when the raise is over; the end of the season ends that."""
    occupants = Occupants()
    occupants.read(HeatingSeason=1.0, EffectiveSetHeatingTemperatureInCelsius=24.0)
    raised = occupants.decide()[WindowController.WindowOpenShareOfStep]
    assert raised == pytest.approx(0.25 * (26.0 - 25.0) / (26.0 - 14.0))
    occupants.next_step()
    occupants.read(EffectiveSetHeatingTemperatureInCelsius=20.0)
    # Integral accumulated from step 0's error (1/12) plus proportional term (0.25/12) against the remembered 25 °C target.
    expected_next = (1.0 / 12.0) + 0.25 * (1.0 / 12.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == pytest.approx(expected_next)
    occupants.read(HeatingSeason=0.0)
    # Outside the heating season the memory resets and the target returns to 22 °C.
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == pytest.approx(
        (1.0 / 12.0) + 0.25 * (26.0 - 22.0) / (26.0 - 14.0)
    )


def test_every_free_pass_decides_from_the_start_of_the_step_and_a_forced_one_repeats_the_last() -> None:
    """Passes with other room temperatures leave no trace; a forced pass publishes the last free one, whatever it reads."""
    occupants = Occupants()
    first = occupants.decide()
    occupants.read(TemperatureIndoorAir=21.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == 0.0
    occupants.read(TemperatureIndoorAir=26.0)
    assert occupants.decide() == first
    occupants.read(TemperatureIndoorAir=21.0)
    assert occupants.decide(force_convergence=True) == first
    assert occupants.controller.state_of_last_free_pass.open_share_of_step == first[WindowController.WindowOpenShareOfStep]


def test_a_house_starts_with_shut_windows() -> None:
    """And without an integral bias or a memory of any heating."""
    state = Occupants().controller.initial_state()
    assert state.windows_are_open is False
    assert state.open_share_of_step == 0.0
    assert state.integral_bias == 0.0
    assert state.warmest_heating_set_temperature_in_celsius is None


def test_every_input_is_mandatory_and_covered_by_default_connections() -> None:
    """Every input is mandatory and has a default connection; output existence is checked by test_default_connection_names.py."""
    controller = Occupants().controller
    connections = [connection for group in controller.default_connections.values() for connection in group]
    assert all(item.is_mandatory for item in controller.inputs)
    assert sorted(connection.target_input_name for connection in connections) == sorted(item.field_name for item in controller.inputs)

"""The window controller: when the occupants open the windows of a building, and for how much of a step."""

import math
from typing import Any, Dict, List, Optional

import pytest
from dataclasses_json.undefined import UndefinedParameterError

from hisim import component as cp
from hisim.component import SingleTimeStepValues
from hisim.components.building import Building, BuildingConfig
from hisim.components.heating_curve import HeatingCurveController, HeatingCurveControllerConfig
from hisim.components.room_thermostat import RoomThermostat, RoomThermostatConfig
from hisim.components.weather import Weather, WeatherConfig
from hisim.components.window_controller import WindowController, WindowControllerConfig, WindowControllerState
from hisim.config import ComponentID, SizingContext
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class Occupants:
    """The controller alone, reading whatever a test writes: at first a 26 °C room on a day outside the heating season, 14 °C outside.

    The room would end the step at 26 °C with shut windows and at 20 °C with open ones, so half the step airs it to 22 °C.
    """

    def __init__(self, name: str = "WindowController") -> None:
        """Build the controller and wire each of its inputs to a value of its own."""
        self.controller = WindowController(SimulationParameters.one_day_only(2021, 900), WindowControllerConfig.preset_standard(name))
        self.sources = {}
        for item in self.controller.inputs:
            source = cp.ComponentOutput("Source", item.field_name, item.loadtype, item.unit, component_id=ComponentID(name="Source"))
            item.source_output = source
            self.sources[item.field_name] = source
        fft.add_global_index_of_components([*self.sources.values(), self.controller])
        self.stsv = SingleTimeStepValues(fft.get_number_of_outputs([*self.sources.values(), self.controller]))
        self.timestep = 0
        self.read(
            TemperatureIndoorAirAtStartOfStepInCelsius=26.0,
            TemperatureIndoorAirWithShutWindowsInCelsius=26.0,
            TemperatureIndoorAirWithOpenWindowsInCelsius=20.0,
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


def test_the_preset_airs_down_to_22_degrees() -> None:
    """The preset names the controller and airs a 26 °C room for half the step, down to 22 °C."""
    occupants = Occupants(name="Upstairs")
    assert occupants.controller.component_name == "Upstairs"
    assert occupants.decide() == {WindowController.WindowOpenShareOfStep: pytest.approx(0.5), WindowController.OpenWindow: 1.0}


@pytest.mark.parametrize("closing_temperature_in_celsius", [math.nan, math.inf, -math.inf, -10.0, 100.0, True])
def test_a_closing_temperature_outside_the_plausible_finite_range_is_refused(closing_temperature_in_celsius: Any) -> None:
    """An impossible or non-finite closing temperature is refused on construction and on reassignment alike."""
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite temperature between"):
        WindowControllerConfig(ComponentID(name="WindowController"), window_closing_temperature_in_celsius=closing_temperature_in_celsius)
    config = WindowControllerConfig.preset_standard("WindowController")
    with pytest.raises(ValueError, match="window_closing_temperature_in_celsius.*finite temperature between"):
        config.window_closing_temperature_in_celsius = closing_temperature_in_celsius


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
    ("shut_in_celsius", "fully_open_in_celsius", "outside_in_celsius", "expected_share"),
    [
        (26.0, 20.0, 14.0, 0.5),  # (26 - 22) / (22 - 14) * (20 - 14) / (26 - 20)
        (26.0, 22.0, 14.0, 1.0),
        (26.0, 25.0, 24.0, 1.0),
        (21.0, 20.0, 14.0, 0.0),
        (26.0, 26.0, 26.0, 0.0),
        (26.0, 27.0, 28.0, 0.0),
        (26.0, 20.0, 23.0, 1.0),
        (26.0, 20.0, 21.0, 0.0),
    ],
)
def test_the_open_share_on_hand_numbers(
    shut_in_celsius: float, fully_open_in_celsius: float, outside_in_celsius: float, expected_share: float
) -> None:
    """Toward 22 °C the share is partial between the two air temperatures, 1 when out of reach and 0 when not needed or useless.

    The last two rows are what a first pass may read, the outside of its step with the room of the step before: outside air above
    22 °C, and outside air above that of the open room. Catches: a wrong ratio, a share outside [0, 1] and a division by zero where open windows change nothing.
    """
    share = WindowController.window_open_share_of_step(
        air_temperature_with_shut_windows_in_celsius=shut_in_celsius,
        air_temperature_with_open_windows_in_celsius=fully_open_in_celsius,
        window_closing_temperature_in_celsius=22.0,
        outside_temperature_in_celsius=outside_in_celsius,
    )
    assert share == pytest.approx(expected_share, rel=1e-14)


def test_the_open_share_clamps_float64_rounding_overshoot_to_one() -> None:
    """When fully_open lies one ULP below closing, IEEE-754 rounding in the share ratio is clamped to 1.0."""
    share = WindowController.window_open_share_of_step(
        air_temperature_with_shut_windows_in_celsius=41.63546145095441,
        air_temperature_with_open_windows_in_celsius=15.455951949557578,
        window_closing_temperature_in_celsius=15.45595194955758,
        outside_temperature_in_celsius=-2.805448257003661,
    )
    assert share == 1.0


@pytest.mark.parametrize(
    ("shut_in_celsius", "fully_open_in_celsius", "outside_in_celsius"),
    [(math.nan, 20.0, 14.0), (26.0, math.nan, 14.0), (math.inf, 20.0, 14.0)],
)
def test_non_finite_room_temperatures_propagate_nan_instead_of_clamping_to_zero(
    shut_in_celsius: float, fully_open_in_celsius: float, outside_in_celsius: float
) -> None:
    """A faulty non-finite room temperature yields NaN so the building refuses the step instead of keeping windows shut."""
    share = WindowController.window_open_share_of_step(
        air_temperature_with_shut_windows_in_celsius=shut_in_celsius,
        air_temperature_with_open_windows_in_celsius=fully_open_in_celsius,
        window_closing_temperature_in_celsius=22.0,
        outside_temperature_in_celsius=outside_in_celsius,
    )
    assert math.isnan(share)


def test_a_warm_room_is_aired_for_half_the_step() -> None:
    """The controller publishes the share and that the windows are open, and both are 0 in a room of 24 °C."""
    occupants = Occupants()
    assert occupants.decide() == {WindowController.WindowOpenShareOfStep: pytest.approx(0.5), WindowController.OpenWindow: 1.0}
    occupants.read(TemperatureIndoorAirAtStartOfStepInCelsius=24.0)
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
    """After a step with a share the windows are open at 22 °C too; after a step that needed none they are shut."""
    occupants = Occupants()
    occupants.decide()
    occupants.next_step()
    occupants.read(TemperatureIndoorAirAtStartOfStepInCelsius=22.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == pytest.approx(0.5)
    occupants.read(TemperatureIndoorAirWithShutWindowsInCelsius=21.9)
    assert occupants.decide() == {WindowController.WindowOpenShareOfStep: 0.0, WindowController.OpenWindow: 1.0}
    occupants.next_step()
    occupants.read(TemperatureIndoorAirWithShutWindowsInCelsius=26.0)
    assert occupants.decide()[WindowController.OpenWindow] == 0.0


def test_the_heat_stored_by_the_energy_manager_stays_in_the_house_for_the_season() -> None:
    """After a raise to 24 °C the occupants air down to 25 °C only, also when the raise is over; the end of the season ends that."""
    occupants = Occupants()
    occupants.read(HeatingSeason=1.0, EffectiveSetHeatingTemperatureInCelsius=24.0)
    raised = occupants.decide()[WindowController.WindowOpenShareOfStep]
    assert raised == pytest.approx((26.0 - 25.0) / (25.0 - 14.0) * (20.0 - 14.0) / (26.0 - 20.0))
    occupants.next_step()
    occupants.read(EffectiveSetHeatingTemperatureInCelsius=20.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == raised
    occupants.read(HeatingSeason=0.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == pytest.approx(0.5)


def test_every_free_pass_decides_from_the_start_of_the_step_and_a_forced_one_repeats_the_last() -> None:
    """Passes with other room temperatures leave no trace; a forced pass publishes the last free one, whatever it reads."""
    occupants = Occupants()
    first = occupants.decide()
    occupants.read(TemperatureIndoorAirWithShutWindowsInCelsius=21.0)
    assert occupants.decide()[WindowController.WindowOpenShareOfStep] == 0.0
    occupants.read(TemperatureIndoorAirWithShutWindowsInCelsius=26.0)
    assert occupants.decide() == first
    occupants.read(TemperatureIndoorAirWithShutWindowsInCelsius=21.0)
    assert occupants.decide(force_convergence=True) == first
    assert occupants.controller.state_of_last_free_pass.open_share_of_step == first[WindowController.WindowOpenShareOfStep]


def test_a_house_starts_with_shut_windows() -> None:
    """And without a memory of any heating."""
    assert Occupants().controller.initial_state() == WindowControllerState(False, 0.0, None)


def test_the_default_connections_name_outputs_that_exist() -> None:
    """Every input is mandatory and is wired by default to a published output of the building, the weather, the thermostat or the heating curve."""
    controller = Occupants().controller
    params = SimulationParameters.one_day_only(2021, 900)
    sizing = SizingContext(
        heating_reference_temperature_in_celsius=-7.0,
        set_heating_temperature_in_celsius=20.0,
        heating_load_in_watt=8000.0,
    )
    building_config = BuildingConfig.preset_german_single_family_home("Building").resolve(sizing)
    heating_curve_config = HeatingCurveControllerConfig.preset_direct_room_heating("HeatingCurveController").resolve(sizing)
    sources: List[cp.Component] = [
        Building(params, building_config),
        Weather(params, WeatherConfig.preset_aachen("Weather")),
        RoomThermostat(params, RoomThermostatConfig.preset_reference_band("RoomThermostat")),
        HeatingCurveController(params, heating_curve_config),
    ]
    connections = [connection for source in sources for connection in controller.default_connections[source.get_classname()]]
    assert all(item.is_mandatory for item in controller.inputs)
    assert sorted(connection.target_input_name for connection in connections) == sorted(item.field_name for item in controller.inputs)
    for source in sources:
        published = {output.field_name for output in source.outputs}
        for connection in controller.default_connections[source.get_classname()]:
            assert connection.source_output_name in published
    assert "i_doublecheck" not in WindowController.__dict__
    assert WindowController.i_doublecheck is cp.Component.i_doublecheck

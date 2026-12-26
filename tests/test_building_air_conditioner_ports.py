"""What the building tells an air conditioner's controller: the air without the unit and the air's response to heat."""

import pytest

from hisim.caching import CacheSettings
from hisim.components.building import Building
from tests.test_building_window_airing import AiredBuilding


@pytest.fixture(autouse=True)
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


class ReadBuilding:
    """The snapshot's building of one step with an air conditioner whose controller reads the building's two outputs."""

    @staticmethod
    def with_an_air_conditioner(
        *, enable_opening_windows: bool = False, is_heating_season: bool = False, room_in_celsius: float = 26.0, windows_are_open: bool = False
    ) -> AiredBuilding:
        """Return the building with an air conditioner wired and its two outputs read.

        Args:
            enable_opening_windows: Whether the occupants may open the windows.
            is_heating_season: Whether the step lies in the heating season, in which they do so beside an air conditioner.
            room_in_celsius: The room air and the thermal mass at the start of the step, in °C.
            windows_are_open: Whether the step before left the windows open.
        """
        aired = AiredBuilding(
            AiredBuilding.config(enable_opening_windows=enable_opening_windows),
            room_in_celsius,
            room_in_celsius,
            has_air_conditioner=True,
            windows_are_open=windows_are_open,
        )
        aired.building.temperature_without_air_conditioner_channel.is_read = True
        aired.building.indoor_air_response_channel.is_read = True
        aired.set_input("heating_season_channel", float(is_heating_season))
        return aired


@pytest.mark.base
@pytest.mark.parametrize(
    ("channel_name", "sign"), [("heat_removed_by_air_conditioner_channel", -1.0), ("heat_delivered_by_air_conditioner_channel", 1.0)]
)
def test_the_two_outputs_do_not_depend_on_what_the_unit_does(channel_name: str, sign: float) -> None:
    """At rest and at 1500 W the building states the same two values, and together they give the air it computes.

    Catches a heat counted with the wrong sign, a direction left out and a response that is not the model's own.
    """
    aired = ReadBuilding.with_an_air_conditioner()
    at_rest = aired.simulate_pass()
    aired.set_input(channel_name, 1500.0)
    running = aired.simulate_pass()
    air_without_in_celsius = at_rest[Building.TemperatureIndoorAirWithoutAirConditionerInCelsius]
    response_in_kelvin_per_watt = at_rest[Building.IndoorAirResponseToHeatInKelvinPerWatt]
    assert air_without_in_celsius == at_rest[Building.TemperatureIndoorAir]
    assert response_in_kelvin_per_watt > 0.0
    assert running[Building.TemperatureIndoorAirWithoutAirConditionerInCelsius] == pytest.approx(air_without_in_celsius, abs=1e-9)
    assert running[Building.IndoorAirResponseToHeatInKelvinPerWatt] == response_in_kelvin_per_watt
    assert running[Building.TemperatureIndoorAir] == pytest.approx(
        air_without_in_celsius + sign * 1500.0 * response_in_kelvin_per_watt, abs=1e-9
    )
    assert AiredBuilding.residual_in_watt(running) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.base
@pytest.mark.parametrize(
    ("room_in_celsius", "airs_without_the_unit"),
    [
        (26.0, True),  # aired to 22 °C for a part of the step, a longer one the more the unit heats
        (22.0, False),  # the windows were left open; the room cools to 21.9 °C, and only the unit's heat makes the occupants air
        (45.0, True),  # windows open for the whole step do not reach 22 °C
    ],
)
@pytest.mark.parametrize("heat_in_watt", [500.0, 3000.0])
def test_the_two_outputs_do_not_depend_on_the_unit_beside_open_windows(
    room_in_celsius: float, airs_without_the_unit: bool, heat_in_watt: float
) -> None:
    """A unit that heats an aired room lengthens the airing; the building still states the air and the response without it.

    Catches the response taken at the airing the unit's own heat causes, which stated 20.3 instead of 22 °C.
    """
    aired = ReadBuilding.with_an_air_conditioner(
        enable_opening_windows=True, is_heating_season=True, room_in_celsius=room_in_celsius, windows_are_open=True
    )
    at_rest = aired.simulate_pass()
    aired.set_input("heat_delivered_by_air_conditioner_channel", heat_in_watt)
    running = aired.simulate_pass()
    assert (at_rest[Building.WindowOpenShareOfStep] > 0.0) == airs_without_the_unit
    assert running[Building.WindowOpenShareOfStep] > 0.0
    air_without_in_celsius = at_rest[Building.TemperatureIndoorAirWithoutAirConditionerInCelsius]
    assert air_without_in_celsius == pytest.approx(at_rest[Building.TemperatureIndoorAir], abs=1e-9)
    assert running[Building.TemperatureIndoorAirWithoutAirConditionerInCelsius] == pytest.approx(air_without_in_celsius, abs=1e-9)
    assert running[Building.IndoorAirResponseToHeatInKelvinPerWatt] == pytest.approx(
        at_rest[Building.IndoorAirResponseToHeatInKelvinPerWatt], rel=1e-9
    )


@pytest.mark.base
def test_open_windows_make_the_air_respond_less() -> None:
    """The response follows the ventilation of the pass: a watt warms an aired room less than one with shut windows."""
    shut = ReadBuilding.with_an_air_conditioner().simulate_pass()
    aired = ReadBuilding.with_an_air_conditioner(enable_opening_windows=True, is_heating_season=True).simulate_pass()
    assert shut[Building.WindowOpenShareOfStep] == 0.0 < aired[Building.WindowOpenShareOfStep]
    assert aired[Building.IndoorAirResponseToHeatInKelvinPerWatt] < shut[Building.IndoorAirResponseToHeatInKelvinPerWatt]


@pytest.mark.base
@pytest.mark.parametrize("extra_conductance_in_watt_per_kelvin", [0.0, 300.0])
def test_the_response_is_the_derivative_of_the_solved_step(extra_conductance_in_watt_per_kelvin: float) -> None:
    """The closed form equals the difference of two solved steps 1000 W apart, with shut and with open windows."""
    building = ReadBuilding.with_an_air_conditioner().building
    conductance = building.thermal_conductance_by_ventilation_in_watt_per_kelvin + extra_conductance_in_watt_per_kelvin

    def air_in_celsius(heat_in_watt: float) -> float:
        """Return the solved indoor air temperature, in °C, with this heat to the air node, in W."""
        return float(building.calc_crank_nicolson(
            internal_heat_gains_in_watt=300.0,
            solar_heat_gains_in_watt=800.0,
            outside_temperature_in_celsius=30.0,
            thermal_mass_temperature_prev_in_celsius=25.0,
            thermal_power_delivered_in_watt=heat_in_watt,
            ventilation_conductance_in_watt_per_kelvin=conductance,
        )[2])

    assert building.indoor_air_response_in_kelvin_per_watt(conductance) == pytest.approx(
        (air_in_celsius(0.0) - air_in_celsius(-1000.0)) / 1000.0, rel=1e-9
    )


@pytest.mark.base
def test_the_building_calculates_nothing_for_outputs_nobody_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a reader the two outputs stay 0 and the response is never computed."""
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0, has_air_conditioner=True)

    def fail(_conductance_in_watt_per_kelvin: float) -> float:
        """Stand for a calculation that must not run."""
        raise AssertionError("The response was computed although nothing reads it.")

    monkeypatch.setattr(aired.building, "indoor_air_response_in_kelvin_per_watt", fail)
    outputs = aired.simulate_pass()
    assert outputs[Building.TemperatureIndoorAirWithoutAirConditionerInCelsius] == 0.0
    assert outputs[Building.IndoorAirResponseToHeatInKelvinPerWatt] == 0.0


@pytest.mark.base
def test_a_reader_without_a_connected_unit_is_refused() -> None:
    """A controller that reads the outputs while no unit's heat reaches the building raises instead of deciding on a wrong air."""
    aired = AiredBuilding(AiredBuilding.config(), 26.0, 26.0)
    aired.building.indoor_air_response_channel.is_read = True
    with pytest.raises(ValueError, match="the heat of none is connected"):
        aired.simulate_pass()

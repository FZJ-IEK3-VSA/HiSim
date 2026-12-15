"""A building configured with both_set_points_every_step holds both set temperatures on every day.

By default the heating season decides which set temperature the theoretical demand holds (owner decision of
2026-12-05, renovisorissues #126). ANSI/ASHRAE Standard 140 heats below the heating set point and cools above the
cooling one at every hour, so on a cold night followed by a sunny afternoon the same day asks for both; the
configuration's switch gives that, and refuses a heating set temperature above the cooling one.
"""

import dataclasses
from typing import List, NamedTuple, Optional

import pytest

from hisim import component as cp
from hisim.caching import CacheSettings
from hisim.components.building import Building
from tests import functions_for_testing as fft
from tests.test_building_one_day_snapshot import OneDaySnapshot, SyntheticDayProfiles


@pytest.mark.base
@pytest.mark.parametrize(
    ("free_in_celsius", "is_heating_season", "both", "expected"),
    [
        (35.0, True, False, None),
        (35.0, True, True, 27.0),
        (17.0, False, False, None),
        (17.0, False, True, 20.0),
        (17.0, True, False, 20.0),
        (35.0, False, False, 27.0),
        (23.0, True, True, None),
        (23.0, False, True, None),
    ],
)
def test_the_set_temperature_held_with_20_heating_and_27_cooling(
    free_in_celsius: float, is_heating_season: bool, both: bool, expected: Optional[float]
) -> None:
    """The season decides by default; with both set points the free room alone decides, on every day."""
    assert (
        Building.set_temperature_held_in_celsius(
            free_indoor_air_temperature_in_celsius=free_in_celsius,
            set_heating_temperature_in_celsius=20.0,
            set_cooling_temperature_in_celsius=27.0,
            is_heating_season=is_heating_season,
            both_set_points_every_step=both,
        )
        == expected
    )


@pytest.mark.base
@pytest.mark.parametrize(("free_in_celsius", "expected"), [(19.0, 20.0), (21.0, 20.0), (20.0, None)])
def test_equal_set_temperatures_hold_the_room_at_that_temperature(free_in_celsius: float, expected: Optional[float]) -> None:
    """20 °C heating and 20 °C cooling (ASHRAE cases 685, 695, 985, 995): heated below, cooled above, never both."""
    assert (
        Building.set_temperature_held_in_celsius(
            free_indoor_air_temperature_in_celsius=free_in_celsius,
            set_heating_temperature_in_celsius=20.0,
            set_cooling_temperature_in_celsius=20.0,
            is_heating_season=True,
            both_set_points_every_step=True,
        )
        == expected
    )


@pytest.mark.base
def test_heating_above_cooling_is_refused_with_both_set_points() -> None:
    """28 °C heating against 25 °C cooling leaves a room at 26 °C too cold and too warm; with both set points that is refused."""
    with pytest.raises(ValueError, match="must not lie above the cooling set temperature"):
        Building.set_temperature_held_in_celsius(
            free_indoor_air_temperature_in_celsius=26.0,
            set_heating_temperature_in_celsius=28.0,
            set_cooling_temperature_in_celsius=25.0,
            is_heating_season=True,
            both_set_points_every_step=True,
        )


class DemandDay(NamedTuple):
    """The theoretical heating and cooling demand of every step of the synthetic day, in W."""

    heating_in_watt: List[float]
    cooling_in_watt: List[float]


def run_in_the_heating_season(both_set_points_every_step: bool) -> DemandDay:
    """Simulate the snapshot's scaled building (20 °C heating and cooling) through the synthetic day, all of it in the heating season.

    The synthetic day's raise of the heating set point is left out: against 20 °C cooling it would lift heating above
    cooling, which the room thermostat never passes on (it caps the raise below the cooling set temperature).
    """
    config = dataclasses.replace(
        OneDaySnapshot.config_for(OneDaySnapshot.SCALED_VARIANT_NAME), both_set_points_every_step=both_set_points_every_step
    )
    building = Building(config=config, my_simulation_parameters=OneDaySnapshot.simulation_parameters())
    building.set_sim_repo(OneDaySnapshot.repository_with_synthetic_weather())
    source_outputs = OneDaySnapshot.wire_synthetic_inputs(building, OneDaySnapshot.SCALED_VARIANT_NAME)
    fft.add_global_index_of_components([*source_outputs.values(), building])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*source_outputs.values(), building]))
    building.i_prepare_simulation()
    input_vectors = OneDaySnapshot.input_vectors_for(OneDaySnapshot.SCALED_VARIANT_NAME)
    day = DemandDay([], [])
    for timestep in range(SyntheticDayProfiles.TIMESTEPS):
        for channel_name, source_output in source_outputs.items():
            stsv.values[source_output.global_index] = input_vectors[channel_name][timestep]
        stsv.values[source_outputs["heating_season_channel"].global_index] = 1.0
        stsv.values[source_outputs["effective_set_heating_temperature_channel"].global_index] = input_vectors[
            "set_heating_temperature_channel"
        ][timestep]
        building.i_save_state()
        building.i_simulate(timestep, stsv, False)
        outputs = OneDaySnapshot.read_outputs(building, stsv)
        day.heating_in_watt.append(outputs[Building.TheoreticalHeatingDemand])
        day.cooling_in_watt.append(outputs[Building.TheoreticalCoolingDemand])
    return day


@pytest.fixture(name="redirected_solar_gain_cache")
def fixture_redirected_solar_gain_cache(tmp_path, monkeypatch) -> None:
    """Send the building's solar-gain cache into a temporary directory, so the test writes nothing into the tree."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path))


@pytest.mark.base
def test_with_both_set_points_a_heating_season_day_asks_for_heating_and_for_cooling(redirected_solar_gain_cache) -> None:
    """On the synthetic day in the heating season the scaled building is heated in the morning and cooled when it overheats.

    Catches: a switch that leaves the season deciding, which never cools on a day of the heating season.
    """
    del redirected_solar_gain_cache
    by_season = run_in_the_heating_season(both_set_points_every_step=False)
    both = run_in_the_heating_season(both_set_points_every_step=True)

    assert all(value == 0.0 for value in by_season.cooling_in_watt)
    assert max(both.heating_in_watt) > 0.0
    assert min(both.cooling_in_watt) < 0.0


@pytest.mark.base
def test_the_switch_is_off_by_default() -> None:
    """Every existing building keeps the season rule."""
    assert OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME).both_set_points_every_step is False

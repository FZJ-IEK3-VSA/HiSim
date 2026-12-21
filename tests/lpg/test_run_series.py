"""The conversion from a household's minute profile to its series for a run (``HouseholdRunSeries``).

The connector cuts its series with these functions on every read, and the Rust engine repeats them
(``roadmap/preparation_phase_spec.md``, D11), so they are tested here on their own: the quantities per minute, the
window, the averaging to the run's timestep, the refusal of a timestep that is not whole minutes, the clip the
sizing uses, the sum over an occupancy's households and the preparation phase's producer of the run series.
"""

import dataclasses
import datetime
from typing import List

import numpy as np
import pytest

from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.run_series import HouseholdRunSeries, HouseholdRunSeriesRequest, OccupancySeries, SummedOccupancySeries
from hisim.window_offset import WindowOffsetError

pytestmark = pytest.mark.base


class Profiles:
    """Minute profiles written by the tests, from 1 January 2021 00:00 on the wall clock."""

    #: The wall-clock minute every test profile starts at.
    START_TIME = "2021-01-01T00:00:00"

    @classmethod
    def of(cls, high: List[float], low: List[float], electricity_in_kwh: List[float], water_in_liter: List[float], heat_in_kwh: List[float]) -> LpgMinuteProfile:
        """Return a profile of the given series, without flexibility events or a car.

        Args:
            high: the persons at a high activity level per minute.
            low: the persons at a low activity level per minute.
            electricity_in_kwh: the electricity per minute, in kWh; without the flexible appliances it is half of it.
            water_in_liter: the warm water per minute, in l.
            heat_in_kwh: the devices' heat gains per minute, in kWh.

        Returns:
            LpgMinuteProfile: the profile.
        """
        return LpgMinuteProfile(
            start_time=cls.START_TIME,
            persons_at_high_activity=high,
            persons_at_low_activity=low,
            electricity_per_minute_in_kwh=electricity_in_kwh,
            electricity_without_flexible_appliances_per_minute_in_kwh=[value / 2 for value in electricity_in_kwh],
            warm_water_per_minute_in_liter=water_in_liter,
            inner_device_heat_gains_per_minute_in_kwh=heat_in_kwh,
            flexibility={},
            car_states={},
            car_locations={},
            driving_distances={},
        )

    @classmethod
    def constant(cls, days: int) -> LpgMinuteProfile:
        """Return a profile of ``days`` whole days with one resident awake and 0.001 kWh, 1 l and 0.0005 kWh per minute.

        Args:
            days: the number of days.

        Returns:
            LpgMinuteProfile: the profile.
        """
        minutes = days * 1440
        return cls.of([1.0] * minutes, [0.0] * minutes, [0.001] * minutes, [1.0] * minutes, [0.0005] * minutes)


def run_series(
    minute_profile: LpgMinuteProfile,
    seconds_per_timestep: int,
    days: int = 1,
    clipped: bool = False,
    year: int = 2021,
    with_flexible_appliances: bool = True,
) -> OccupancySeries:
    """Return the series of a run of ``days`` whole days from 1 January of ``year``.

    Args:
        minute_profile: the household's profile.
        seconds_per_timestep: the run's timestep, in s.
        days: the run's length in days.
        clipped: whether the window ends where the profile does.
        year: the run's year.
        with_flexible_appliances: whether the electricity includes the washing machine and the dishwasher.

    Returns:
        OccupancySeries: the run's series.
    """
    start = datetime.datetime(year, 1, 1)
    return HouseholdRunSeries.of_household(
        minute_profile,
        year=year,
        window_start=start,
        window_end=start + datetime.timedelta(days=days),
        seconds_per_timestep=seconds_per_timestep,
        clipped_to_the_profile=clipped,
        with_flexible_appliances=with_flexible_appliances,
        source="The test profile",
    )


def test_the_minute_values_are_residents_body_heat_and_powers_in_watt() -> None:
    """Catches a wrong body heat per person, a lost factor of 1000 * 60, or series of different lengths.

    Two persons at a high and one at a low activity level give 3 residents and 2 * 150 + 100 = 400 W; 0.001 kWh in
    a minute is 60 W. The rows end with the shortest series, here the warm water's two minutes.
    """
    profile = Profiles.of([2.0, 0.0, 1.0], [1.0, 2.0, 0.0], [0.001, 0.0, 0.002], [0.5, 0.0], [0.0005, 0.0, 0.0])

    minute_values = HouseholdRunSeries.minute_values_of(profile, with_flexible_appliances=True)

    assert minute_values["number_of_residents"].tolist() == [3.0, 2.0]
    assert minute_values["heating_by_residents_in_watt"].tolist() == [400.0, 200.0]
    assert minute_values["electricity_consumption_in_watt"].tolist() == pytest.approx([60.0, 0.0])
    assert minute_values["water_consumption_in_liter"].tolist() == [0.5, 0.0]
    assert minute_values["inner_device_heat_gains_in_watt"].tolist() == pytest.approx([30.0, 0.0])


def test_the_run_reads_the_electricity_with_or_without_the_flexible_appliances_as_asked() -> None:
    """Catches the two electricity series swapped, or the choice applied to another series than the electricity."""
    profile = Profiles.constant(days=1)

    with_appliances = run_series(profile, 60)
    without_appliances = run_series(profile, 60, with_flexible_appliances=False)

    assert with_appliances.electricity_consumption_in_watt == pytest.approx([60.0] * 1440)
    assert without_appliances.electricity_consumption_in_watt == pytest.approx([30.0] * 1440)
    assert without_appliances.heating_by_devices_in_watt == with_appliances.heating_by_devices_in_watt
    assert without_appliances.number_of_residents == with_appliances.number_of_residents


def test_a_minutely_run_reads_every_minute_of_its_window() -> None:
    """Catches a minute lost or shifted at 60 s, where no averaging happens: a January day is the profile's first 1440 minutes."""
    minutes = 2 * 1440
    profile = Profiles.of([1.0] * minutes, [0.0] * minutes, [float(minute) / 60000 for minute in range(minutes)], [0.0] * minutes, [0.0] * minutes)

    series = run_series(profile, seconds_per_timestep=60)

    assert len(series.electricity_consumption_in_watt) == 1440
    assert series.electricity_consumption_in_watt == pytest.approx([float(minute) for minute in range(1440)])


def test_a_coarser_timestep_averages_the_powers_sums_the_water_and_rounds_the_residents_down() -> None:
    """Catches a power summed instead of averaged, warm water averaged instead of summed, or residents rounded up.

    At 900 s a timestep holds 15 minutes. In the first one, one resident is awake for 8 minutes and two for 7, so the
    mean is 1.47 and the series says 1; 0.001 kWh and 1 l per minute give 60 W and 15 l.
    """
    minutes = 1440
    high = [1.0] * 8 + [2.0] * 7 + [1.0] * (minutes - 15)
    profile = Profiles.of(high, [0.0] * minutes, [0.001] * minutes, [1.0] * minutes, [0.0005] * minutes)

    series = run_series(profile, seconds_per_timestep=900)

    assert len(series.electricity_consumption_in_watt) == 96
    assert series.electricity_consumption_in_watt[0] == pytest.approx(60.0)
    assert series.heating_by_devices_in_watt[0] == pytest.approx(30.0)
    assert series.water_consumption_in_liter[0] == pytest.approx(15.0)
    assert series.number_of_residents[0] == 1
    assert series.heating_by_residents_in_watt[0] == pytest.approx((8 * 150 + 7 * 300) / 15)


def test_a_timestep_of_no_whole_minutes_is_refused_with_the_profiles_name() -> None:
    """Catches a 90 s run read as one minute per timestep, which would cut 16 hours of the household into a day."""
    with pytest.raises(ValueError, match="The test profile has one value per minute"):
        run_series(Profiles.constant(days=1), seconds_per_timestep=90)


def test_the_clip_ends_a_leap_years_window_where_a_365_day_profile_ends() -> None:
    """Catches the clip not applied, or applied to a profile that covers the year: a generated leap year keeps 366 days."""
    with pytest.raises(WindowOffsetError):
        run_series(Profiles.constant(days=365), seconds_per_timestep=3600, days=366, year=2024)

    assert len(run_series(Profiles.constant(days=365), seconds_per_timestep=3600, days=366, clipped=True, year=2024).number_of_residents) == 365 * 24
    assert len(run_series(Profiles.constant(days=367), seconds_per_timestep=3600, days=366, clipped=True, year=2024).number_of_residents) == 366 * 24


def test_the_households_are_summed_value_by_value_into_read_only_arrays() -> None:
    """Catches a sum that drops a household, copies the first household's list, or arrays a reader could change for another."""
    first = run_series(Profiles.constant(days=1), seconds_per_timestep=3600)
    second = run_series(Profiles.of(*([[2.0] * 1440] + [[0.0] * 1440] + [[0.002] * 1440] * 2 + [[0.0] * 1440])), seconds_per_timestep=3600)

    summed = SummedOccupancySeries.sum_of([first, second])

    assert summed.electricity_consumption_in_watt.tolist() == pytest.approx([60.0 + 120.0] * 24)
    assert summed.number_of_residents.tolist() == [3] * 24
    assert isinstance(summed.number_of_residents.tolist()[0], int), "whole residents stay whole, as the sum of the lists was"
    assert summed.water_consumption_in_liter.tolist() == pytest.approx([60.0 + 0.12] * 24)
    assert not summed.electricity_consumption_in_watt.flags.writeable
    with pytest.raises(ValueError, match="at least one household"):
        SummedOccupancySeries.sum_of([])


def test_the_producer_answers_each_request_with_its_households_summed_over_its_window() -> None:
    """Catches the producer reading the window or timestep of another request, clipping a window, or pairing keys and profiles loosely."""
    request = HouseholdRunSeriesRequest(
        lpg_result_keys=("first", "second"),
        year=2021,
        window_start="2021-01-01T00:00:00",
        window_end="2021-01-02T00:00:00",
        seconds_per_timestep=3600,
        with_flexible_appliances=False,
        minute_profiles=(Profiles.constant(days=1), Profiles.constant(days=1)),
    )
    longer = HouseholdRunSeriesRequest(
        lpg_result_keys=("first",), year=2021, window_start="2021-01-01T00:00:00", window_end="2021-01-03T00:00:00",
        seconds_per_timestep=900, with_flexible_appliances=True, minute_profiles=(Profiles.constant(days=2),),
    )

    one_day, two_days = HouseholdRunSeries.produce_missing([request, longer], None)

    assert one_day.electricity_consumption_in_watt.tolist() == pytest.approx([2 * 30.0] * 24), "half the electricity without the flexible appliances"
    assert two_days.electricity_consumption_in_watt.tolist() == pytest.approx([60.0] * 2 * 96)
    with pytest.raises(WindowOffsetError):
        HouseholdRunSeries.produce_missing([dataclasses.replace(longer, window_end="2021-01-04T00:00:00")], None)
    with pytest.raises(ValueError):
        HouseholdRunSeries.produce_missing([dataclasses.replace(request, minute_profiles=request.minute_profiles[:1])], None)


def test_the_sum_over_the_households_is_the_builtin_sum_bit_for_bit() -> None:
    """Catches a sum that adds the households one after the other: Python's ``sum()``, which the occupancy took, compensates.

    Three households of 1e16, 1 and -1e16 give 1 with ``sum()`` and 0 added in order; a single household's -0.0 is
    0.0, as ``0 + -0.0``; whole numbers stay whole.
    """
    columns = [np.array([1e16, -0.0, 2.5]), np.array([1.0, 0.0, 0.5]), np.array([-1e16, 0.0, 1.0])]

    summed = SummedOccupancySeries.builtin_sum_of(columns).tolist()

    assert summed == [sum(values) for values in zip(*(column.tolist() for column in columns))] == [1.0, 0.0, 4.0]
    assert str(SummedOccupancySeries.builtin_sum_of([np.array([-0.0])]).tolist()[0]) == "0.0"
    whole = SummedOccupancySeries.builtin_sum_of([np.array([1, 2]), np.array([3, 4])]).tolist()
    assert whole == [4, 6] and all(isinstance(value, int) for value in whole)

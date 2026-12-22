"""A household's series for the run: its LoadProfileGenerator minutes on the run's clock, cut to the window, averaged.

The minute profile (:class:`hisim.lpg.household_result.LpgHouseholdResult`) holds the generator's values per wall-clock
minute of a whole year. :meth:`HouseholdRunSeries.of_household` turns it into one value per timestep of a run in
three steps: the occupancy's quantities per minute (:meth:`HouseholdRunSeries.minute_values_of`), the run's
standard-time window cut out (:meth:`hisim.lpg.local_time.LpgLocalTime.window_in_standard_time`), and the minutes
averaged to the run's timestep. The functions are pure: they read only their arguments, so the Rust engine can
repeat them (``roadmap/preparation_phase_spec.md``, D11).

:meth:`HouseholdRunSeries.produce_missing` is the producer of the preparation phase's ``HOUSEHOLD_RUN_SERIES``: one
:class:`HouseholdRunSeriesRequest` per occupancy, answered with its households' series summed in list order
(:class:`SummedOccupancySeries`).
"""

import datetime
from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, List, NamedTuple, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim.caching.keys import KeyMaterial
from hisim.lpg.household_result import LpgHouseholdResult
from hisim.lpg.local_time import LpgLocalTime


class OccupancySeries(NamedTuple):
    """The five series an occupancy publishes, one value per timestep of the run."""

    #: The electrical power the household draws, in W.
    electricity_consumption_in_watt: List[float]
    #: The heat the devices release into the building, in W.
    heating_by_devices_in_watt: List[float]
    #: The warm water drawn in each timestep, in l.
    water_consumption_in_liter: List[float]
    #: The residents' body heat, in W.
    heating_by_residents_in_watt: List[float]
    #: The number of residents at home.
    number_of_residents: List[float]


@dataclass(frozen=True)
class SummedOccupancySeries:
    """The five series an occupancy publishes, summed over its households, as read-only arrays of one value per timestep.

    A component keeps a reference to these arrays, not a copy; they are marked read-only so that no reader can change
    them for another (``roadmap/preparation_phase_spec.md`` §4.6).
    """

    #: The electrical power the households draw, in W.
    electricity_consumption_in_watt: np.ndarray
    #: The heat the devices release into the building, in W.
    heating_by_devices_in_watt: np.ndarray
    #: The warm water drawn in each timestep, in l.
    water_consumption_in_liter: np.ndarray
    #: The residents' body heat, in W.
    heating_by_residents_in_watt: np.ndarray
    #: The number of residents at home.
    number_of_residents: np.ndarray

    @classmethod
    def sum_of(cls, series_of_the_households: Sequence[OccupancySeries]) -> "SummedOccupancySeries":
        """Sum the households' series value by value, as Python's built-in ``sum()`` over the households does.

        The occupancy always took ``sum()`` over the households' values of a timestep, so this sum gives the same
        values bit for bit and of the same type (:meth:`builtin_sum_of`). Example: two households drawing 100 W and
        50 W in a timestep give 150 W there; residents counted in whole numbers stay whole numbers.

        Args:
            series_of_the_households: one series per household, all of one length.

        Returns:
            SummedOccupancySeries: the sums, as read-only arrays.

        Raises:
            ValueError: if no household is given.
        """
        if not series_of_the_households:
            raise ValueError("An occupancy's run series sums at least one household.")
        sums: Dict[str, np.ndarray] = {}
        for name in OccupancySeries._fields:
            total = cls.builtin_sum_of([np.asarray(getattr(series, name)) for series in series_of_the_households])
            total.setflags(write=False)
            sums[name] = total
        return cls(**sums)

    @staticmethod
    def builtin_sum_of(columns: Sequence[np.ndarray]) -> np.ndarray:
        """Return, value by value, what Python's built-in ``sum()`` gives over the columns' values, in the same type.

        Whole numbers are added exactly. Floats are added as CPython (3.12 on) adds them: from ``0 + first`` on, with
        Neumaier's compensation, whose sum is added at the end when it is not zero and finite. So three households of
        1e16, 1 and -1e16 W give 1 W, as ``sum()`` does, where adding them one after the other gives 0 W, and a single
        household's -0.0 becomes 0.0, as ``0 + -0.0`` does.

        Args:
            columns: one array of values per household, all of one length.

        Returns:
            np.ndarray: the sums, of integers when every column holds integers, else of floats.
        """
        if all(column.dtype.kind in "iub" for column in columns):
            exact = np.zeros(len(columns[0]), dtype=np.int64)
            for column in columns:
                exact = exact + column
            return exact
        result = 0.0 + columns[0].astype(float)
        compensation = np.zeros(len(result))
        with np.errstate(invalid="ignore", over="ignore"):
            for column in columns[1:]:
                values = column.astype(float)
                total = result + values
                compensation = compensation + np.where(np.abs(result) >= np.abs(values), (result - total) + values, (values - total) + result)
                result = total
            compensated: np.ndarray = np.where((compensation != 0) & np.isfinite(compensation), result + compensation, result)
        return compensated


@dataclass(frozen=True)
class HouseholdRunSeriesRequest:
    """The request of one occupancy's run series: its households' results by key, the run's window and timestep.

    The households' minute profiles travel with the request as a payload that is not hashed; their keys stand for
    them in the key. Example: an occupancy of CHR01 run as a week at 900 s asks for the one key of CHR01's result, the
    year 2021, the week's start and end, 900 and the profile with the flexible appliances.
    """

    #: The keys of the households' ``LPG_HOUSEHOLD_RESULT``, in list order.
    lpg_result_keys: Tuple[str, ...]
    #: The run's year, onto which the profiles are laid.
    year: int
    #: The run's first instant, in standard time, ISO 8601.
    window_start: str
    #: The run's end, in standard time, ISO 8601.
    window_end: str
    #: The run's timestep, in s.
    seconds_per_timestep: int
    #: Whether the electricity includes the flexible appliances (the washing machine, the dryer and the dishwasher).
    with_flexible_appliances: bool
    #: The households' minute profiles, in the order of :attr:`lpg_result_keys`; not key material.
    minute_profiles: Tuple[LpgHouseholdResult, ...] = field(default=(), metadata=KeyMaterial.PAYLOAD)


class HouseholdRunSeries:
    """Turns one household's minute profile into its series for a run: standard time, window, averaging."""

    #: The heat one resident gives off, in W: at a high activity level (awake) and at a low one (asleep).
    BODY_HEAT_PER_PERSON_IN_WATT: ClassVar[Tuple[float, float]] = (150, 100)

    @classmethod
    def minute_values_of(cls, minute_profile: LpgHouseholdResult, with_flexible_appliances: bool) -> pd.DataFrame:
        """Return a household's minute profile in the occupancy's quantities, one row per minute of the profile.

        The residents' number is the sum of the persons at a high and at a low activity level, and their body heat
        is :attr:`BODY_HEAT_PER_PERSON_IN_WATT` per person at each level. An energy per minute in kWh becomes a
        power in W by a factor of 1000 * 60. The electricity is the profile's series with or without the flexible
        appliances, as ``with_flexible_appliances`` says. The rows run as long as the shortest series.
        Example: two persons at a high and one at a low activity level, 0.001 kWh of electricity and 0.5 l of warm
        water in a minute give 3 residents, 400 W of body heat, 60 W of electricity and 0.5 l.

        The arithmetic and its order are the ones the occupancy has always used, so a profile gives the same values
        bit for bit whether it was just computed or read from the cache.

        Args:
            minute_profile: the household's profile as the LoadProfileGenerator wrote it.
            with_flexible_appliances: whether the electricity includes the flexible appliances.

        Returns:
            pd.DataFrame: the columns ``number_of_residents``, ``heating_by_residents_in_watt``,
                ``electricity_consumption_in_watt``, ``water_consumption_in_liter`` and
                ``inner_device_heat_gains_in_watt``.
        """
        electricity_per_minute_in_kwh = (
            minute_profile.electricity_per_minute_in_kwh
            if with_flexible_appliances
            else minute_profile.electricity_without_flexible_appliances_per_minute_in_kwh
        )
        activity_values = [minute_profile.persons_at_high_activity, minute_profile.persons_at_low_activity]
        minutes_of_activity = min(len(values) for values in activity_values)
        heating_by_residents = [0.0] * minutes_of_activity
        number_of_residents: List[float] = [0] * minutes_of_activity
        for level, gain in enumerate(cls.BODY_HEAT_PER_PERSON_IN_WATT):
            for minute in range(minutes_of_activity):
                number_of_residents[minute] += activity_values[level][minute]
                heating_by_residents[minute] = heating_by_residents[minute] + gain * activity_values[level][minute]

        minute_columns = {
            "number_of_residents": number_of_residents,
            "heating_by_residents_in_watt": heating_by_residents,
            # 1 kWh per minute is 60 000 W
            "electricity_consumption_in_watt": pd.to_numeric(
                pd.Series(electricity_per_minute_in_kwh) * 1000 * 60
            ).tolist(),
            "water_consumption_in_liter": pd.to_numeric(pd.Series(minute_profile.warm_water_per_minute_in_liter)).tolist(),
            "inner_device_heat_gains_in_watt": pd.to_numeric(
                pd.Series(minute_profile.inner_device_heat_gains_per_minute_in_kwh) * 1000 * 60
            ).tolist(),
        }
        minutes_in_common = min(len(values) for values in minute_columns.values())
        return pd.DataFrame({name: values[:minutes_in_common] for name, values in minute_columns.items()})

    @classmethod
    def of_household(
        cls,
        minute_profile: LpgHouseholdResult,
        *,
        year: int,
        window_start: datetime.datetime,
        window_end: datetime.datetime,
        seconds_per_timestep: int,
        clipped_to_the_profile: bool,
        with_flexible_appliances: bool,
        source: str,
    ) -> OccupancySeries:
        """Return the run's series of one household: its minutes on the run's clock, cut to the window and averaged.

        The minutes (:meth:`minute_values_of`) are put onto the run's standard-time clock and the run's window is
        cut out (:meth:`hisim.lpg.local_time.LpgLocalTime.window_in_standard_time`); the profile starts where its
        activity files say, laid onto the run's year. The window holds the whole days from ``window_start`` to
        ``window_end``. A timestep of several minutes then gets the mean of its minutes for a power, the sum for the
        warm water and the mean rounded down for the residents. Example: a 900 s run of a week reads the week's
        10 080 minutes and averages them to 672 timesteps.

        With ``clipped_to_the_profile`` the window ends at the profile's last whole timestep instead, when the
        profile ends before the window does; the yearly sum the sizing reads uses it. Example: the shipped profile of
        525 600 minutes, laid onto the leap year 2024, ends on 30 December 23:59, so the window of the whole year is
        clipped to its first 365 days; a generated profile of 2024 runs to 1 January 2025 and is not clipped.

        Args:
            minute_profile: the household's profile as the LoadProfileGenerator wrote it.
            year: the run's year, onto which the profile is laid.
            window_start: the run's first instant, in standard time.
            window_end: the run's end, in standard time; only the whole days between start and end count.
            seconds_per_timestep: the run's timestep, in s; a whole number of minutes.
            clipped_to_the_profile: whether the window ends where the profile does, when that is earlier.
            with_flexible_appliances: whether the electricity includes the flexible appliances.
            source: names the profile in error messages, e.g. ``"The LoadProfileGenerator profile of Occupancy"``.

        Returns:
            OccupancySeries: one value per timestep of the run.

        Raises:
            ValueError: if the run's timestep is not a whole number of minutes.
            hisim.window_offset.WindowOffsetError: if the profile does not cover the run's window.
        """
        # A timestep averages whole minutes of the profile: at 90 s a timestep would read one minute, and a
        # day of 960 timesteps 16 hours of the household, without an error.
        if seconds_per_timestep % LpgLocalTime.SECONDS_PER_MINUTE:
            raise ValueError(
                f"{source} has one value per minute, so the run's timestep must be a whole multiple of a minute; "
                f"{seconds_per_timestep} s is not."
            )
        simulation_time_span = window_end - window_start
        minutes_per_timestep = int(seconds_per_timestep / 60)
        steps_desired = int(simulation_time_span.days * 24 * (3600 / seconds_per_timestep))
        minute_values = cls.minute_values_of(minute_profile, with_flexible_appliances)
        first_label = LpgLocalTime.first_label_in_year(minute_profile.start_time, year)
        if clipped_to_the_profile:
            # The standard-time labels are a gapless grid of minutes, so the profile covers as many minutes from the
            # window's start as it has labels from there on.
            _positions, labels = LpgLocalTime.standard_time_rows(first_label, len(minute_values))
            minutes_covered = int((labels >= pd.Timestamp(window_start)).sum())
            steps_desired = min(steps_desired, minutes_covered // minutes_per_timestep)
        steps_desired_in_minutes = steps_desired * minutes_per_timestep

        initial_data = LpgLocalTime.window_in_standard_time(
            minute_values=minute_values,
            first_label=first_label,
            window_start=window_start,
            window_minutes=steps_desired_in_minutes,
            source=source,
        )

        electricity_consumption = initial_data["electricity_consumption_in_watt"].tolist()
        heating_by_residents = initial_data["heating_by_residents_in_watt"].tolist()
        number_of_residents = initial_data["number_of_residents"].tolist()
        water_consumption = initial_data["water_consumption_in_liter"].tolist()
        heating_by_devices = initial_data["inner_device_heat_gains_in_watt"].tolist()

        # average data, when time resolution of inputs is coarser than time resolution of simulation
        if minutes_per_timestep > 1:
            # power needs averaging, not sum
            electricity_consumption = [
                sum(electricity_consumption[n : n + minutes_per_timestep]) / minutes_per_timestep
                for n in range(0, steps_desired_in_minutes, minutes_per_timestep)
            ]
            heating_by_devices = [
                sum(heating_by_devices[n : n + minutes_per_timestep]) / minutes_per_timestep
                for n in range(0, steps_desired_in_minutes, minutes_per_timestep)
            ]
            water_consumption = [
                sum(water_consumption[n : n + minutes_per_timestep])
                for n in range(0, steps_desired_in_minutes, minutes_per_timestep)
            ]
            heating_by_residents = [
                sum(heating_by_residents[n : n + minutes_per_timestep]) / minutes_per_timestep
                for n in range(0, steps_desired_in_minutes, minutes_per_timestep)
            ]
            number_of_residents = [
                int(sum(number_of_residents[n : n + minutes_per_timestep]) / minutes_per_timestep)
                for n in range(0, steps_desired_in_minutes, minutes_per_timestep)
            ]

        return OccupancySeries(
            electricity_consumption_in_watt=electricity_consumption,
            heating_by_devices_in_watt=heating_by_devices,
            water_consumption_in_liter=water_consumption,
            heating_by_residents_in_watt=heating_by_residents,
            number_of_residents=number_of_residents,
        )

    @classmethod
    def produce_missing(cls, requests: Sequence[HouseholdRunSeriesRequest], simulation_parameters: Any) -> List[SummedOccupancySeries]:
        """Return the run series of every request: the preparation phase's producer of ``HOUSEHOLD_RUN_SERIES``.

        Each household's series is cut to the request's window, which the profile must cover
        (:meth:`of_household`), and the households are summed in list order (:meth:`SummedOccupancySeries.sum_of`).

        Args:
            requests: one request per occupancy.
            simulation_parameters: unused; the request carries what the series depend on.

        Returns:
            List[SummedOccupancySeries]: one summed series per request, in their order.
        """
        del simulation_parameters
        return [
            SummedOccupancySeries.sum_of(
                [
                    cls.of_household(
                        minute_profile,
                        year=request.year,
                        window_start=datetime.datetime.fromisoformat(request.window_start),
                        window_end=datetime.datetime.fromisoformat(request.window_end),
                        seconds_per_timestep=request.seconds_per_timestep,
                        clipped_to_the_profile=False,
                        with_flexible_appliances=request.with_flexible_appliances,
                        source=f"The LoadProfileGenerator profile {key}",
                    )
                    for key, minute_profile in zip(request.lpg_result_keys, request.minute_profiles, strict=True)
                ]
            )
            for request in requests
        ]

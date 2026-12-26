"""Select a single weather year from a raw weather table and remap its timestamps onto a calendar year.

A weather file may cover one year or several, and a simulation's calendar year ``C`` can differ from the
weather year ``W`` it reads from the file. This module holds the two pure operations for that:

- :func:`select_weather_year_rows` filters a parsed weather table to the rows belonging to ``W`` and
  verifies that the year is present and complete.
- :func:`remap_to_calendar` maps a ``W``-indexed raw weather frame onto ``C`` by matching calendar date
  ``(month, day, time)`` in the source's fixed-offset standard time (never daylight-saving wall time).
  When ``W`` is a 365-day year and ``C`` is a leap year, 28 February is copied to 29 February; when ``W``
  is a leap year and ``C`` is a 365-day year, 29 February is dropped.

This module imports only the standard library, pandas and :mod:`hisim.window_offset`, so it belongs cleanly
to the weather producer's import closure.
"""

import calendar
import datetime
from typing import ClassVar, Optional

import pandas as pd

from hisim.window_offset import WindowOffset

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class CalendarConstants:
    """Calendar lengths and leap-day coordinates used for weather-year selection and remapping."""

    #: Number of days in a non-leap calendar year, in days.
    COMMON_YEAR_DAYS: ClassVar[int] = 365
    #: Number of days in a leap calendar year, in days.
    LEAP_YEAR_DAYS: ClassVar[int] = 366
    #: Number of hours in one standard-time calendar day, in hours.
    HOURS_PER_DAY: ClassVar[int] = 24
    #: Month number of February.
    FEBRUARY: ClassVar[int] = 2
    #: Month number of March.
    MARCH: ClassVar[int] = 3
    #: Day-of-month of 28 February, copied to 29 February when remapping a common year onto a leap year.
    FEB_28_DAY: ClassVar[int] = 28
    #: Day-of-month of 29 February, dropped when remapping a leap year onto a common year.
    FEB_29_DAY: ClassVar[int] = 29


def select_weather_year_rows(
    data: pd.DataFrame,
    *,
    year_column: str,
    weather_year: int,
    filepath: str,
    rows_per_hour: Optional[int] = None,
) -> pd.DataFrame:
    """Return the rows of ``data`` whose ``year_column`` equals ``weather_year``, with a fresh 0..N-1 index.

    A multi-year or single-year weather file declares the calendar year of each row in ``year_column``.
    For example, selecting ``weather_year=2020`` from a quarter-hourly 2019--2020 file returns the 35 136
    rows of 2020 in file order.

    Args:
        data: Raw weather table read from a weather data file.
        year_column: Name of the column holding each row's calendar year.
        weather_year: Requested weather year to select.
        filepath: Source file path, included in error messages.
        rows_per_hour: When given, assert that the selected rows match a full year of ``weather_year``
            at this constant resolution (``366 * 24 * rows_per_hour`` for a leap year,
            ``365 * 24 * rows_per_hour`` otherwise).

    Returns:
        pd.DataFrame: Filtered copy of ``data`` containing only ``weather_year``, indexed 0..N-1.

    Raises:
        ValueError: If ``year_column`` is absent, ``weather_year`` does not appear in it, or the selected
            row count does not match a complete year at ``rows_per_hour``.
    """
    if year_column not in data.columns:
        raise ValueError(
            f"The weather file {filepath!r} has no year column {year_column!r}, "
            f"so weather_year={weather_year} cannot be selected from it."
        )
    years_series = pd.to_numeric(data[year_column], errors="coerce")
    available = sorted({int(value) for value in years_series.dropna().unique()})
    if weather_year not in available:
        listed = ", ".join(str(value) for value in available) if available else "none"
        raise ValueError(
            f"The weather file {filepath!r} does not contain weather_year={weather_year}; "
            f"available years: {listed}."
        )
    selected = data.loc[years_series == weather_year].reset_index(drop=True)
    if rows_per_hour is not None:
        expected_days = (
            CalendarConstants.LEAP_YEAR_DAYS if calendar.isleap(weather_year) else CalendarConstants.COMMON_YEAR_DAYS
        )
        expected_rows = expected_days * CalendarConstants.HOURS_PER_DAY * rows_per_hour
        if len(selected) != expected_rows:
            raise ValueError(
                f"Year {weather_year} in the weather file {filepath!r} holds {len(selected)} rows, "
                f"expected {expected_rows} for a complete {expected_days}-day year at {rows_per_hour} rows per hour."
            )
    return selected


def remap_to_calendar(
    raw_data: pd.DataFrame,
    *,
    weather_year: int,
    calendar_year: int,
) -> pd.DataFrame:
    """Remap a full-year raw weather frame from ``weather_year`` onto ``calendar_year`` by calendar date.

    Every row is mapped by ``(month, day, time)`` in the source's fixed-offset standard time (derived from
    ``raw_data.index`` via :meth:`WindowOffset.standard_time_labels`), never in a daylight-saving wall clock,
    so spring and autumn DST transitions of either year neither drop nor duplicate any hour. For example,
    remapping a 365-day 2019 frame onto leap year 2020 copies 28 February to 29 February and maps 1 March
    through 31 December onto the same calendar dates of 2020 (366 days total); remapping a 366-day 2024
    frame onto 2021 drops 29 February (365 days total).

    Args:
        raw_data: Raw weather frame covering all days of ``weather_year`` on an evenly spaced
            :class:`pandas.DatetimeIndex` starting on 1 January of ``weather_year``.
        weather_year: Calendar year currently carried by ``raw_data``'s standard-time labels.
        calendar_year: Target calendar year to stamp the remapped frame onto.

    Returns:
        pd.DataFrame: Copy of ``raw_data`` whose rows match every calendar date of ``calendar_year`` and
        whose index stands in the source's fixed-offset standard time on ``calendar_year``.

    Raises:
        ValueError: If ``raw_data`` is not indexed by a complete, evenly spaced full year of
            ``weather_year`` starting on 1 January.
    """
    if not isinstance(raw_data.index, pd.DatetimeIndex):
        raise ValueError(
            f"Cannot remap a weather frame indexed by {type(raw_data.index).__name__}; expected DatetimeIndex."
        )
    if len(raw_data) < 2:
        raise ValueError(
            f"Cannot remap a weather frame with {len(raw_data)} row(s); expected a full year of {weather_year}."
        )
    fixed_tz: Optional[datetime.timezone] = None
    if raw_data.index.tz is not None:
        first_stamp = raw_data.index[0]
        utc_offset = first_stamp.utcoffset()
        if utc_offset is None:
            raise ValueError(f"Cannot determine the UTC offset of weather frame timezone {raw_data.index.tz!r}.")
        standard_offset = utc_offset - (first_stamp.dst() or datetime.timedelta(0))
        fixed_tz = datetime.timezone(standard_offset)

    standard_labels = WindowOffset.standard_time_labels(raw_data.index)
    step = standard_labels[1] - standard_labels[0]
    one_day = pd.Timedelta(days=1)
    if step <= pd.Timedelta(0) or one_day % step != pd.Timedelta(0):
        raise ValueError(
            f"Weather frame step {step} must be positive and divide one day evenly before remapping."
        )
    if not bool(((standard_labels[1:] - standard_labels[:-1]) == step).all()):
        raise ValueError(
            f"Weather frame standard-time labels for year {weather_year} are not evenly spaced at {step}."
        )
    years_in_index = sorted({int(value) for value in standard_labels.year.unique()})
    if years_in_index != [weather_year]:
        raise ValueError(
            f"Expected weather frame timestamps in year {weather_year}, found {years_in_index}."
        )
    expected_days = (
        CalendarConstants.LEAP_YEAR_DAYS if calendar.isleap(weather_year) else CalendarConstants.COMMON_YEAR_DAYS
    )
    expected_rows = expected_days * int(one_day // step)
    if standard_labels[0].month != 1 or standard_labels[0].day != 1 or len(raw_data) != expected_rows:
        raise ValueError(
            f"Weather frame for year {weather_year} does not cover a complete {expected_days}-day year "
            f"from 1 January (first label {standard_labels[0]}, {len(raw_data)} rows, expected {expected_rows})."
        )

    if weather_year == calendar_year and raw_data.index.tz == fixed_tz:
        return raw_data.copy()

    source_is_leap = calendar.isleap(weather_year)
    target_is_leap = calendar.isleap(calendar_year)
    if target_is_leap and not source_is_leap:
        is_feb_28 = (standard_labels.month == CalendarConstants.FEBRUARY) & (
            standard_labels.day == CalendarConstants.FEB_28_DAY
        )
        remapped = pd.concat(
            [
                raw_data.loc[standard_labels.month < CalendarConstants.MARCH],
                raw_data.loc[is_feb_28],
                raw_data.loc[standard_labels.month >= CalendarConstants.MARCH],
            ],
            axis=0,
        )
    elif source_is_leap and not target_is_leap:
        is_feb_29 = (standard_labels.month == CalendarConstants.FEBRUARY) & (
            standard_labels.day == CalendarConstants.FEB_29_DAY
        )
        remapped = raw_data.loc[~is_feb_29].copy()
    else:
        remapped = raw_data.copy()

    first_in_calendar = standard_labels[0].replace(year=calendar_year)
    remapped.index = pd.date_range(start=first_in_calendar, periods=len(remapped), freq=step, tz=fixed_tz)
    return remapped

"""Take one year out of a weather file and lay it onto the run's calendar year by date.

A weather file covers one year or several, and a run may name the year whose weather it gets. This module holds the
two halves of that, both in :class:`WeatherYearSelection`: the rows of the year are taken from the file and checked
against the dates they state, and the finished frame is moved onto the same dates of the calendar year. 29 February is
a copy of 28 February if the weather's year has none, and is left out if the calendar year has none.

It imports only the standard library and pandas, because it belongs to the import closure of the weather producer.
"""

import calendar
import datetime
from dataclasses import dataclass
from typing import NamedTuple, Optional, Tuple

import pandas as pd

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class YearLayout(NamedTuple):
    """How the rows of one kind of weather file state the time they belong to.

    Example: a quarter-hourly NSRDB file has two lines above its column header, four rows an hour, and the columns
    ``Year``, ``Month``, ``Day``, ``Hour`` and ``Minute``.
    """

    #: The name of the year column.
    year_column: str
    #: The number of lines above the column header, as the source's reader skips them.
    skipped_lines: int
    #: How many rows the file has per hour.
    rows_per_hour: int
    #: The columns of the month, the day, the hour and, where the rows are to be checked for it, the minute.
    date_columns: Tuple[str, ...]
    #: The number of a day's first hour: 0, or 1 in a file that counts the hours from 1 to 24.
    first_hour: int = 0

    def years_of(self, years: pd.Series, filepath: str) -> pd.Series:
        """Return the year column as numbers, after checking that every cell holds a year.

        Args:
            years: the cells of the year column, in the file's order and with the index 0, 1, 2, ...
            filepath: the file, for the error.

        Returns:
            pd.Series: the years, all whole numbers.

        Raises:
            ValueError: if a cell is empty, no number or no whole number. The message names the line.
        """
        numbers = pd.to_numeric(years, errors="coerce")
        # The remainder of an empty cell, of text and of an infinite number is NaN, which is not 0 either.
        no_year = (numbers % 1 != 0).to_numpy()
        if no_year.any():
            row = int(no_year.argmax())
            raise ValueError(
                f"The weather file {filepath!r} has {str(years.iloc[row])!r} in its year column {self.year_column!r} in line "
                f"{self.line_of(row)}, which is not a year."
            )
        return numbers

    def line_of(self, row: int) -> int:
        """Return the line of the file a row stands in, both the row counted from 0 and the line from 1.

        Example: with two lines above the column header, row 0 stands in line 4.
        """
        return self.skipped_lines + 2 + row


@dataclass(frozen=True)
class WeatherYearSelection:
    """The year a run lives in, and the year of the weather file whose weather it gets.

    Example: a run of 2021 with the weather of 2019. :meth:`rows_of` takes the rows of 2019 from the file, the reader
    labels them with :attr:`stamped_year`, 2019, and derives from them what depends on the sun of that year, and
    :meth:`on_calendar` moves the finished frame onto the same dates of 2021. Without a weather year both methods
    return what they are given, so the file's rows are laid onto the calendar year by position.
    """

    #: The simulated calendar year.
    calendar_year: int
    #: The year to take from the file, or ``None``.
    weather_year: Optional[int] = None

    @property
    def stamped_year(self) -> int:
        """The year a reader labels the rows with: the weather year, or without one the calendar year."""
        return self.calendar_year if self.weather_year is None else self.weather_year

    def rows_of(self, data: pd.DataFrame, layout: YearLayout, filepath: str) -> pd.DataFrame:
        """Return the rows of the weather year, after checking that they are the whole year in order.

        Example: 2020 from a quarter-hourly file of 2019 and 2020 gives the 35 136 rows of 2020.

        Args:
            data: all rows of the file, with the index 0, 1, 2, ...
            layout: how the rows state their time.
            filepath: the file, for the errors.

        Returns:
            pd.DataFrame: the rows with a new index from 0, or ``data`` itself without a weather year.

        Raises:
            ValueError: if a column of the layout is missing, a cell of the year column holds no year, the file does not
                have the weather year or not all of its rows, or a row states another date than the one due in its place.
        """
        if self.weather_year is None:
            return data
        for column in (layout.year_column, *layout.date_columns):
            if column not in data.columns:
                raise ValueError(
                    f"The weather file {filepath!r} has no column {column!r}, so weather_year={self.weather_year} cannot be selected from it."
                )
        years = layout.years_of(data[layout.year_column], filepath)
        available = ", ".join(str(int(year)) for year in sorted(years.unique()))
        if not (years == self.weather_year).any():
            raise ValueError(
                f"The weather file {filepath!r} does not contain weather_year={self.weather_year}; available years: {available}."
            )
        selected = data.loc[years == self.weather_year]
        due = pd.date_range(
            datetime.datetime(self.weather_year, 1, 1),
            datetime.datetime(self.weather_year + 1, 1, 1),
            freq=pd.Timedelta(hours=1) / layout.rows_per_hour,
            inclusive="left",
        )
        if len(selected) != len(due):
            raise ValueError(
                f"Year {self.weather_year} in the weather file {filepath!r} holds {len(selected)} rows, not the {len(due)} of a "
                f"whole year with {layout.rows_per_hour} per hour; available years: {available}."
            )
        for column, expected in zip(layout.date_columns, (due.month, due.day, due.hour + layout.first_hour, due.minute), strict=False):
            wrong = pd.to_numeric(selected[column], errors="coerce").to_numpy() != expected.to_numpy()
            if wrong.any():
                position = int(wrong.argmax())
                raise ValueError(
                    f"The weather file {filepath!r} has {str(selected[column].iloc[position])!r} in its column {column!r} in line "
                    f"{layout.line_of(int(selected.index[position]))}, where the row of {due[position]} is due. The rows of a "
                    "weather year have to be the whole year in order."
                )
        return selected.reset_index(drop=True)

    def on_calendar(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Move a frame of the weather year onto the same dates of the calendar year.

        Example: 2019 moved onto 2020 has 366 days: 29 February is a copy of 28 February, and 1 March to 31 December stay
        on their dates. 2024 moved onto 2021 loses its 29 February.

        Args:
            frame: the rows of the weather year in the order of time, labelled in the place's standard time.

        Returns:
            pd.DataFrame: the rows labelled with the calendar year in the same clock, or ``frame`` itself without a weather
            year.

        Raises:
            ValueError: if the labels are not the whole weather year, evenly spaced at a fixed offset from UTC. A clock with
                daylight saving is refused: its switches fall on other dates in the other year.
        """
        if self.weather_year is None:
            return frame
        labels = pd.DatetimeIndex(frame.index)
        first, step = labels[0], labels[1] - labels[0]

        def labels_of(year: int) -> pd.DatetimeIndex:
            """The labels of a whole year in the clock and at the step of the frame."""
            return pd.date_range(first.replace(year=year), pd.Timestamp(year + 1, 1, 1, tz=labels.tz), freq=step, inclusive="left")

        if not isinstance(labels.tz, datetime.timezone) or (first.month, first.day) != (1, 1) or not labels.equals(labels_of(self.weather_year)):
            raise ValueError(
                f"Only a whole year {self.weather_year}, evenly spaced at a fixed offset from UTC, can be moved onto {self.calendar_year}; "
                f"the weather frame has {len(labels)} rows from {first} to {labels[-1]} in the time zone {labels.tz}."
            )
        if calendar.isleap(self.calendar_year) and not calendar.isleap(self.weather_year):
            last_of_february = (labels.month == 2) & (labels.day == 28)
            frame = pd.concat([frame[labels.month < 3], frame[last_of_february], frame[labels.month >= 3]])
        elif calendar.isleap(self.weather_year) and not calendar.isleap(self.calendar_year):
            frame = frame[(labels.month != 2) | (labels.day != 29)]
        return frame.set_axis(labels_of(self.calendar_year), axis="index")

    def interpolated_on_calendar(self, interpolated: pd.DataFrame, samples: pd.DataFrame) -> pd.DataFrame:
        """Move an interpolated frame onto the calendar year, and interpolate anew where that gives a sample new neighbours.

        If only one of the two years has a 29 February, days meet that do not follow each other in the file. A value
        between them has to lie between the samples of the calendar year. Example: with 8.7 °C at 23:00 on 28 February and
        11.3 °C at 00:00 on the copied 29 February, 23:30 gets 10.0 °C, whatever the file's 1 March begins with.

        Args:
            interpolated: the frame of the weather year with every gap between two samples filled linearly.
            samples: the same rows with the gaps still empty.

        Returns:
            pd.DataFrame: ``interpolated`` on the calendar year (:meth:`on_calendar`).
        """
        moved = self.on_calendar(interpolated)
        if self.weather_year is None or calendar.isleap(self.weather_year) == calendar.isleap(self.calendar_year):
            return moved
        gaps = self.on_calendar(samples).isna()
        gaps[~pd.DatetimeIndex(gaps.index).month.isin([2, 3])] = False
        return moved.mask(gaps).interpolate(method="linear")

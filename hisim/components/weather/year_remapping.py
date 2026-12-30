"""Take one year out of a weather file and lay it onto the run's calendar year by date.

A weather file covers one year or several, and a run may name the year whose weather it gets. This module holds the
two halves of that, both in :class:`WeatherYearSelection`: the rows of the year are taken from the file and checked
against the dates they state, and the finished frame is moved onto the same dates of the calendar year. 29 February is
a copy of 28 February if the weather's year has none, and is left out if the calendar year has none. How a kind of file
states the dates of its rows is a :class:`YearLayout`.

It imports only the standard library and pandas, because it belongs to the import closure of the weather producer.
"""

import calendar
from dataclasses import dataclass
from numbers import Integral
from typing import Any, NamedTuple, Optional, Tuple

import pandas as pd

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def integer_minute_in_range(value: object) -> Optional[int]:
    """Return ``int(value)`` when ``value`` is a non-boolean integer in 0..59, else ``None``."""
    if isinstance(value, bool) or not isinstance(value, Integral):
        return None
    minute = int(value)
    return minute if 0 <= minute < 60 else None


class _YearLayoutFields(NamedTuple):
    """Fields of :class:`YearLayout`."""

    #: The name of the year column.
    year_column: str
    #: The name of the month column.
    month_column: str
    #: The name of the day column.
    day_column: str
    #: The name of the hour column.
    hour_column: str
    #: The name of the minute column, or ``None`` if the minute of a row is not compared with the one due.
    minute_column: Optional[str]
    #: The number of lines above the column header.
    skipped_lines: int
    #: How many rows the file has per hour.
    rows_per_hour: int
    #: The number of a day's first hour: 0, or 1 in a file that counts the hours from 1 to 24.
    first_hour: int = 0
    #: How many days the file may hold when its rows are laid onto the calendar year by position.
    days_by_position: Tuple[int, ...] = (365,)
    #: The name of the minute column when every row of the file shares one constant sampling minute in 0..59, or ``None``.
    constant_minute_column: Optional[str] = None


class YearLayout(_YearLayoutFields):
    """How the rows of one kind of weather file state the time they belong to, and how many a year has.

    Example: a quarter-hourly NSRDB file has two lines above its column header, four rows an hour, and the columns
    ``Year``, ``Month``, ``Day``, ``Hour`` and ``Minute``.
    """

    def __new__(
        cls,
        year_column: str,
        month_column: str,
        day_column: str,
        hour_column: str,
        minute_column: Optional[str],
        skipped_lines: int,
        rows_per_hour: int,
        first_hour: int = 0,
        days_by_position: Tuple[int, ...] = (365,),
        constant_minute_column: Optional[str] = None,
    ) -> "YearLayout":
        """Construct a layout after enforcing that minute-column policies do not conflict."""
        if minute_column is not None and constant_minute_column is not None:
            raise ValueError("YearLayout cannot declare both minute_column and constant_minute_column.")
        if constant_minute_column is not None and rows_per_hour != 1:
            raise ValueError(
                f"YearLayout constant_minute_column requires rows_per_hour == 1, got {rows_per_hour}."
            )
        return super().__new__(
            cls,
            year_column,
            month_column,
            day_column,
            hour_column,
            minute_column,
            skipped_lines,
            rows_per_hour,
            first_hour,
            days_by_position,
            constant_minute_column,
        )

    def _replace(self, **kwargs: Any) -> "YearLayout":  # type: ignore[override]  # pylint: disable=arguments-differ
        """Return a new layout with selected fields replaced, re-enforcing invariants."""
        return type(self)(**{**self._asdict(), **kwargs})

    @staticmethod
    def parse_minute_cell(raw_value: object) -> Optional[int]:
        """Return the integer minute in 0..59 a single cell states, or ``None`` if the cell is not one.

        Accepts non-boolean integers (``numbers.Integral``) in 0..59 and ASCII digit strings (with optional
        surrounding whitespace, such as ``"30"`` or ``" 30 "``) representing an integer in 0..59. Booleans,
        floating-point values (including integral floats such as ``30.0``), strings that are not plain ASCII
        digits (such as ``"1e1"`` or ``"30.0"``), negative numbers, values above 59, blank cells and non-numeric
        text all return ``None``.

        Args:
            raw_value: one cell from a weather file's minute column.

        Returns:
            Optional[int]: the parsed minute in 0..59, or ``None``.
        """
        minute = integer_minute_in_range(raw_value)
        if minute is not None:
            return minute
        if isinstance(raw_value, str):
            token = raw_value.strip()
            if token.isascii() and token.isdigit():
                stripped = token.lstrip("0") or "0"
                if len(stripped) <= 2:
                    parsed = int(stripped)
                    return parsed if parsed < 60 else None
        return None

    def constant_minute_of(self, rows: pd.DataFrame, filepath: str) -> int:
        """Return the one constant integer sampling minute in 0..59 shared by every row of the file.

        Example: an hourly NSRDB file carries ``30`` in every row of its ``Minute`` column, and the PVGIS Seville
        file carries ``10``.

        Args:
            rows: all rows of the file, indexed by their row in the file, counted from 0.
            filepath: the file, for the error.

        Returns:
            int: the file's constant sampling minute, in 0..59.

        Raises:
            ValueError: if this layout names no constant minute column, the column is missing or empty, or any row
                holds anything other than the one constant integer in 0..59 (including booleans, floats, blank cells,
                or text that is not a plain ASCII integer in 0..59). The message names the offending raw cell and its
                line in the file.
        """
        if self.constant_minute_column is None:
            raise ValueError(f"The layout of {filepath!r} declares no constant minute column.")
        column = self.constant_minute_column
        if column not in rows.columns:
            raise ValueError(
                f"The weather file {filepath!r} has no column {column!r}, so the sampling minute of its rows cannot be read."
            )
        if rows.empty:
            raise ValueError(f"The weather file {filepath!r} has no rows in its column {column!r}.")
        series = rows[column]
        first_raw = series.iloc[0]
        first_parsed = self.parse_minute_cell(first_raw)
        if (
            first_parsed is not None
            and (isinstance(first_raw, str) or pd.api.types.is_integer_dtype(series.dtype))
            and not series.isna().any()
            and bool((series == first_raw).all())
        ):
            return first_parsed
        first_minute: Optional[int] = None
        first_line = 0
        for row_index, raw_value in zip(rows.index, series, strict=True):
            line = self.line_of(int(row_index))
            parsed = self.parse_minute_cell(raw_value)
            if parsed is None:
                raise ValueError(
                    f"The weather file {filepath!r} has {str(raw_value)!r} in its column {column!r} in line {line}, "
                    "which is not an integer minute in 0..59."
                )
            if first_minute is None:
                first_minute = parsed
                first_line = line
            elif parsed != first_minute:
                raise ValueError(
                    f"The weather file {filepath!r} has {str(raw_value)!r} in its column {column!r} in line {line}, "
                    f"different from {first_minute} in line {first_line}; every row must share one constant minute in 0..59."
                )
        assert first_minute is not None
        return first_minute

    def years_of(self, years: pd.Series, filepath: str) -> pd.Series:
        """Return the year column as numbers, after checking that every cell holds a year.

        Args:
            years: the cells of the year column, in the file's order and with the index 0, 1, 2, ...
            filepath: the file, for the error.

        Returns:
            pd.Series: the years, all whole numbers.

        Raises:
            ValueError: if a cell is empty or anything else than a whole number of four digits. The message names the line.
        """
        numbers = pd.to_numeric(years, errors="coerce")
        # An empty cell and text are NaN here and lie in no range; a column of True and False counts as 1 and 0.
        no_year = ~(numbers.between(1000, 9999) & (numbers % 1 == 0)).to_numpy()
        if no_year.any():
            row = int(no_year.argmax())
            raise ValueError(
                f"The weather file {filepath!r} has {str(years.iloc[row])!r} in its year column {self.year_column!r} in line "
                f"{self.line_of(row)}, which is not a year of four digits."
            )
        return numbers

    def line_of(self, row: int) -> int:
        """Return the line of the file a row stands in, both the row counted from 0 and the line from 1.

        Example: with two lines above the column header, row 0 stands in line 4.
        """
        return self.skipped_lines + 2 + row

    def check_row_count(self, rows: int, filepath: str) -> None:
        """Refuse a file that cannot be laid onto the calendar year by position, because its rows are not one year.

        Example: a ten-minute file of 365 days has 52 560 rows. One with 8760 would otherwise pass for an hourly year.

        Args:
            rows: the number of rows in the file.
            filepath: the file, for the error.

        Raises:
            ValueError: if the rows are none of the numbers of days in :attr:`days_by_position`.
        """
        rows_per_year = {days: days * 24 * self.rows_per_hour for days in self.days_by_position}
        if rows not in rows_per_year.values():
            allowed = " or ".join(f"the {count} of a {days}-day year" for days, count in rows_per_year.items())
            raise ValueError(f"The weather file {filepath!r} holds {rows} rows, not {allowed} with {self.rows_per_hour} per hour.")

    def check_dates(self, rows: pd.DataFrame, year: int, filepath: str) -> None:
        """Refuse rows that are not a whole year in order, by comparing the date each one states with the one due there.

        Args:
            rows: the rows, as many as the year has, indexed by their row in the file, counted from 0.
            year: the year whose dates are due.
            filepath: the file, for the error.

        Raises:
            ValueError: if a column is missing, a row states another date, or a declared
                :attr:`constant_minute_column` is not one constant integer in 0..59. The message names the first
                such line and what is due there.
        """
        due = pd.date_range(f"{year}-01-01", periods=len(rows), freq=pd.Timedelta(hours=1) / self.rows_per_hour)
        dates = {self.month_column: due.month, self.day_column: due.day, self.hour_column: due.hour + self.first_hour}
        if self.minute_column is not None:
            dates[self.minute_column] = due.minute
        for column in dates:
            if column not in rows.columns:
                raise ValueError(f"The weather file {filepath!r} has no column {column!r}, so the dates of its rows cannot be checked.")
        expected = pd.DataFrame(dates, index=rows.index)
        # A cell that is no number becomes NaN, which differs from every number.
        wrong = rows[list(dates)].apply(pd.to_numeric, errors="coerce") != expected
        if wrong.to_numpy().any():
            position = int(wrong.any(axis="columns").to_numpy().argmax())
            column = str(wrong.iloc[position].idxmax())
            raise ValueError(
                f"The weather file {filepath!r} has {str(rows[column].iloc[position])!r} in its column {column!r} in line "
                f"{self.line_of(int(rows.index[position]))}, where {expected[column].iloc[position]} is due, for the row of "
                f"{due[position]:%d %B %H:%M}. The rows have to be a whole year in order."
            )
        if self.constant_minute_column is not None:
            self.constant_minute_of(rows, filepath)


@dataclass(frozen=True)
class WeatherYearSelection:
    """The year a run lives in, and the year of the weather file whose weather it gets.

    Example: a run of 2021 with the weather of 2019. :meth:`rows_of` takes the rows of 2019 from the file, the reader
    labels them with :attr:`stamped_year`, 2019, and derives from them what depends on the sun of that year, and
    :meth:`on_calendar` moves the finished frame onto the same dates of 2021. Without a weather year both methods
    return what they are given, so the file's rows are laid onto the calendar year by position. A reader that leaves the
    last step out delivers a frame labelled with 2019, in which the run of 2021 does not find its window.
    """

    #: The simulated calendar year.
    calendar_year: int
    #: The year to take from the file, or ``None``.
    weather_year: Optional[int] = None

    def __post_init__(self) -> None:
        """Refuse a weather year that is no whole number, such as ``"2019"`` or ``2019.0``, before a file is searched for it.

        Raises:
            ValueError: if the weather year is neither ``None`` nor an ``int``.
        """
        if self.weather_year is not None and (isinstance(self.weather_year, bool) or not isinstance(self.weather_year, int)):
            raise ValueError(f"weather_year has to be an int such as 2019, not {self.weather_year!r} ({type(self.weather_year).__name__}).")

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
            pd.DataFrame: the rows with a new index from 0. Without a weather year ``data`` itself, of which the number
            of rows (:meth:`YearLayout.check_row_count`) and any declared :attr:`YearLayout.constant_minute_column`
            (:meth:`YearLayout.constant_minute_of`) are checked.

        Raises:
            ValueError: if a column of the layout is missing, a cell of the year column holds no year, the file does not
                have the weather year or not all of its rows, or a row states another date than the one due in its place
                (:meth:`YearLayout.check_dates`). Without a weather year, if the file does not hold one year.
        """
        if self.weather_year is None:
            layout.check_row_count(len(data), filepath)
            if layout.constant_minute_column is not None:
                layout.constant_minute_of(data, filepath)
            return data
        if layout.year_column not in data.columns:
            raise ValueError(
                f"The weather file {filepath!r} has no column {layout.year_column!r}, so weather_year={self.weather_year} cannot be selected from it."
            )
        years = layout.years_of(data[layout.year_column], filepath)
        available = ", ".join(str(int(year)) for year in sorted(years.unique()))
        selected = data.loc[years == self.weather_year]
        if selected.empty:
            raise ValueError(
                f"The weather file {filepath!r} does not contain weather_year={self.weather_year}; available years: {available}."
            )
        rows_per_year = (366 if calendar.isleap(self.weather_year) else 365) * 24 * layout.rows_per_hour
        if len(selected) != rows_per_year:
            raise ValueError(
                f"Year {self.weather_year} in the weather file {filepath!r} holds {len(selected)} rows, not the {rows_per_year} of a "
                f"whole year with {layout.rows_per_hour} per hour; available years: {available}."
            )
        layout.check_dates(selected, self.weather_year, filepath)
        return selected.reset_index(drop=True)

    def on_calendar(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Move a frame of the weather year onto the same dates of the calendar year.

        Example: 2019 moved onto 2020 has 366 days: 29 February is a copy of 28 February, and 1 March to 31 December stay
        on their dates. 2024 moved onto 2021 loses its 29 February. The rows themselves are copied. What a later step
        interpolates between them follows their new neighbours, so the last interval of 28 February leads to the first row
        of the copied day, and the last interval of the copied day to 1 March.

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

        def labels_of(year: int) -> pd.DatetimeIndex:
            """The labels of a whole year in the clock and at the step of the frame."""
            end = pd.Timestamp(year + 1, 1, 1, tz=labels.tz)
            return pd.date_range(labels[0].replace(year=year), end, freq=labels[1] - labels[0], inclusive="left")

        # A time zone answers with an offset for no particular instant only if it has a single one.
        has_fixed_offset = labels.tz is not None and labels.tz.utcoffset(None) is not None
        starts_the_year = len(labels) > 1 and labels[1] > labels[0] and (labels[0].month, labels[0].day) == (1, 1)
        if not (has_fixed_offset and starts_the_year and labels.equals(labels_of(self.weather_year))):
            raise ValueError(
                f"Only a whole year {self.weather_year}, evenly spaced at a fixed offset from UTC, can be moved onto {self.calendar_year}; "
                f"the weather frame has {len(labels)} rows from {labels.min()} to {labels.max()} in the time zone {labels.tz}."
            )
        if calendar.isleap(self.calendar_year) and not calendar.isleap(self.weather_year):
            last_of_february = (labels.month == 2) & (labels.day == 28)
            frame = pd.concat([frame[labels.month < 3], frame[last_of_february], frame[labels.month >= 3]])
        elif calendar.isleap(self.weather_year) and not calendar.isleap(self.calendar_year):
            frame = frame[(labels.month != 2) | (labels.day != 29)]
        return frame.set_axis(labels_of(self.calendar_year), axis="index")

    def interpolated_on_calendar(self, interpolated: pd.DataFrame, samples: pd.DataFrame) -> pd.DataFrame:
        """Move an interpolated frame onto the calendar year, and interpolate anew where that gives a sample new neighbours.

        In every column each second row is a sample and the row between two samples is their mean. If only one of the two
        years has a 29 February, the day after 28 February does not follow it in the file, and the rows between the last
        samples of the one and the first of the other are means of samples that no longer meet. Example: with 8.7 °C at 23:00
        on 28 February and 11.3 °C at 00:00 on the copied 29 February, 23:30 gets 10.0 °C, whatever the file's 1 March
        begins with. The end of the copied day leads to 1 March as in the file.

        Args:
            interpolated: the frame of the weather year with every gap between two samples filled linearly, from midnight on.
            samples: the rows with the gaps still empty. Only which rows of a day are gaps is read, so they may still stand in
                another clock, a whole number of hours away.

        Returns:
            pd.DataFrame: ``interpolated`` on the calendar year (:meth:`on_calendar`).
        """
        moved = self.on_calendar(interpolated)
        if self.weather_year is None or calendar.isleap(self.weather_year) == calendar.isleap(self.calendar_year):
            return moved
        labels = pd.DatetimeIndex(moved.index)
        midnight = int(labels.searchsorted(pd.Timestamp(self.calendar_year, 2, 28, tz=labels.tz) + pd.Timedelta(days=1)))
        around_midnight = slice(midnight - 2, midnight + 2)
        gaps = samples.iloc[around_midnight].isna().to_numpy(copy=True)
        gaps[[0, -1]] = False  # between two samples of the same day
        moved.iloc[around_midnight] = moved.iloc[around_midnight].mask(gaps).interpolate(method="linear")
        return moved

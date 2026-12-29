"""How one year is taken out of a weather file and laid onto the calendar year by date (hisim/components/weather/year_remapping.py)."""

from __future__ import annotations

import datetime
import zoneinfo
from typing import Any, Optional

import numpy as np
import pandas as pd
import pytest

from hisim.components.weather.year_remapping import WeatherYearSelection, YearLayout


def _synthetic_year_frame(
    year: int,
    *,
    freq: str = "1h",
    tz: Any = datetime.timezone(datetime.timedelta(hours=1)),
    minutes_offset: int = 0,
) -> pd.DataFrame:
    """Build a full-year raw frame whose temperature encodes ``(month, day, hour)`` uniquely."""
    days = 366 if pd.Timestamp(year, 1, 1).is_leap_year else 365
    steps_per_day = int(pd.Timedelta(days=1) // pd.Timedelta(freq))
    start = pd.Timestamp(year, 1, 1, tz=tz) + pd.Timedelta(minutes=minutes_offset)
    index = pd.date_range(start=start, periods=days * steps_per_day, freq=freq)
    encoded = index.month * 10000.0 + index.day * 100.0 + index.hour + index.minute / 60.0
    return pd.DataFrame({"T": encoded, "GHI": encoded * 2.0}, index=index)


@pytest.mark.base
class TestYearLayout:
    """What :class:`YearLayout` reads and refuses: the year column, the number of rows and their dates."""

    LAYOUT = YearLayout("year", "month", "day", "hour", None, skipped_lines=2, rows_per_hour=1)

    def test_years_and_lines(self) -> None:
        """Catches a changed year, and a line number that does not count the header lines."""
        assert self.LAYOUT.years_of(pd.Series([2019, 2020]), "file.csv").tolist() == [2019, 2020]
        assert self.LAYOUT.line_of(0) == 4

    @pytest.mark.parametrize("cell", ["BROKEN", None, 2019.5, float("inf"), 19, -2019, True])
    def test_a_cell_that_is_no_year_is_refused_with_its_line(self, cell: Any) -> None:
        """Catches a row left out without a word because its year cannot be read."""
        with pytest.raises(ValueError, match=r"file\.csv.*'year' in line 5, which is not a year"):
            self.LAYOUT.years_of(pd.Series([2019, cell, 2019]), "file.csv")

    def test_a_column_of_truth_values_holds_no_year(self) -> None:
        """Catches True and False read as the years 1 and 0."""
        with pytest.raises(ValueError, match="'True' in its year column 'year' in line 4, which is not a year"):
            self.LAYOUT.years_of(pd.Series([True, False]), "file.csv")

    def test_only_a_year_of_an_allowed_length_is_laid_by_position(self) -> None:
        """Catches a file of another resolution or length taken for a year."""
        ten_minutes = self.LAYOUT._replace(rows_per_hour=6, days_by_position=(365, 366))
        self.LAYOUT.check_row_count(8760, "file.csv")
        for rows in (52560, 52704):
            ten_minutes.check_row_count(rows, "file.csv")
        with pytest.raises(ValueError, match=r"file\.csv' holds 8784 rows, not the 8760 of a 365-day year with 1 per hour"):
            self.LAYOUT.check_row_count(8784, "file.csv")
        with pytest.raises(ValueError, match="holds 8760 rows, not the 52560 of a 365-day year or the 52704 of a 366-day year with 6 per hour"):
            ten_minutes.check_row_count(8760, "file.csv")

    def test_a_row_at_another_minute_is_refused_where_the_minute_is_compared(self) -> None:
        """Catches a layout or a comparison without the minute, and a line counted in the selected rows instead of the file."""
        table = _hours_of(2019).assign(minute=0)
        table.loc[100, "minute"] = 30
        table.index += 8760
        self.LAYOUT.check_dates(table, 2019, "file.csv")
        with pytest.raises(ValueError, match=r"file\.csv' has '30' in its column 'minute' in line 8864, where 0 is due, for the row of 05 January 04:00"):
            self.LAYOUT._replace(minute_column="minute").check_dates(table, 2019, "file.csv")

    @pytest.mark.parametrize(
        "raw_value, expected",
        [
            (0, 0),
            (10, 10),
            (30, 30),
            (59, 59),
            (np.int64(15), 15),
            ("0", 0),
            ("09", 9),
            (" 30 ", 30),
            ("59", 59),
            (True, None),
            (False, None),
            (np.bool_(True), None),
            (-1, None),
            (60, None),
            (30.0, None),
            (10.5, None),
            (float("nan"), None),
            (None, None),
            ("30.0", None),
            ("1e1", None),
            ("-1", None),
            ("60", None),
            ("True", None),
            ("abc", None),
            ("", None),
        ],
    )
    def test_parse_minute_cell_accepts_only_integer_minutes_in_range(self, raw_value: Any, expected: Optional[int]) -> None:
        """Catches booleans, integral floats, out-of-range numbers or text parsed as valid sampling minutes."""
        assert YearLayout.parse_minute_cell(raw_value) == expected

    def test_constant_minute_of_reads_one_constant_minute_and_refuses_bad_rows_with_their_line(self) -> None:
        """Catches missing, empty, mixed, boolean, float or undeclared constant minute columns."""
        layout = self.LAYOUT._replace(constant_minute_column="Minute")
        assert layout.constant_minute_of(pd.DataFrame({"Minute": [10, 10, 10]}), "file.dat") == 10
        assert layout.constant_minute_of(pd.DataFrame({"Minute": ["30", " 30 ", "30"]}), "file.dat") == 30

        with pytest.raises(ValueError, match="declares no constant minute column"):
            self.LAYOUT.constant_minute_of(pd.DataFrame({"Minute": [30]}), "file.dat")
        with pytest.raises(ValueError, match="has no column 'Minute'"):
            layout.constant_minute_of(pd.DataFrame({"Other": [30]}), "file.dat")
        with pytest.raises(ValueError, match="has no rows in its column 'Minute'"):
            layout.constant_minute_of(pd.DataFrame({"Minute": []}), "file.dat")
        with pytest.raises(ValueError, match="'10' in its column 'Minute' in line 6, different from 30 in line 4"):
            layout.constant_minute_of(pd.DataFrame({"Minute": ["30", "30", "10"]}), "file.dat")
        with pytest.raises(ValueError, match="'True' in its column 'Minute' in line 4, which is not an integer minute in 0..59"):
            layout.constant_minute_of(pd.DataFrame({"Minute": [True, True]}), "file.dat")
        with pytest.raises(ValueError, match="'oops' in its column 'Minute' in line 5, which is not an integer minute in 0..59"):
            layout.constant_minute_of(pd.DataFrame({"Minute": ["30", "oops", "30"]}), "file.dat")


def _hours_of(*years: int) -> pd.DataFrame:
    """Return an hourly table of whole years, one after the other, with their dates and a value per row."""
    hours = pd.DatetimeIndex([hour for year in years for hour in pd.date_range(f"{year}-01-01", f"{year}-12-31 23:00", freq="h")])
    return pd.DataFrame({"year": hours.year, "month": hours.month, "day": hours.day, "hour": hours.hour, "value": np.arange(len(hours))})


@pytest.mark.base
class TestRowsOfTheWeatherYear:
    """:meth:`WeatherYearSelection.rows_of`."""

    LAYOUT = YearLayout("year", "month", "day", "hour", None, skipped_lines=2, rows_per_hour=1)

    def rows_of(self, table: pd.DataFrame, weather_year: Optional[int]) -> pd.DataFrame:
        """Select a weather year for a run of 2021."""
        return WeatherYearSelection(2021, weather_year).rows_of(table, self.LAYOUT, "multi.csv")

    def test_each_year_is_taken_whole_with_an_index_from_zero(self) -> None:
        """Catches rows of the wrong year, or an index that later lookups by position would misread."""
        table = _hours_of(2019, 2020)
        pd.testing.assert_frame_equal(self.rows_of(table, 2019), table.iloc[:8760], check_exact=True)
        pd.testing.assert_frame_equal(self.rows_of(table, 2020), table.iloc[8760:].reset_index(drop=True), check_exact=True)
        whole_file = _hours_of(2019)
        assert self.rows_of(whole_file, None) is whole_file
        assert (WeatherYearSelection(2021).stamped_year, WeatherYearSelection(2021, 2019).stamped_year) == (2021, 2019)

    def test_hours_counted_from_one_are_read_as_such(self) -> None:
        """Catches the hourly NSRDB files, whose day has the hours 1 to 24, taken for shifted ones."""
        table = _hours_of(2019)
        table["hour"] += 1
        selected = WeatherYearSelection(2021, 2019).rows_of(table, self.LAYOUT._replace(first_hour=1), "file.dat")
        pd.testing.assert_frame_equal(selected, table, check_exact=True)
        with pytest.raises(ValueError, match="'1' in its column 'hour' in line 4, where 0 is due, for the row of 01 January 00:00"):
            self.rows_of(table, 2019)

    def test_a_year_or_column_that_is_missing_and_a_part_of_a_year_are_refused(self) -> None:
        """Catches a year served although the file does not have it whole."""
        table = _hours_of(2019, 2020)
        with pytest.raises(ValueError, match=r"multi\.csv.*weather_year=2022; available years: 2019, 2020"):
            self.rows_of(table, 2022)
        for column in ("year", "day"):
            with pytest.raises(ValueError, match=f"multi.csv.*has no column '{column}'"):
                self.rows_of(table.drop(columns=column), 2019)
        with pytest.raises(ValueError, match=r"Year 2020.*holds 8760 rows, not the 8784.*available years: 2019, 2020"):
            self.rows_of(table.iloc[:-24], 2020)

    def test_rows_out_of_order_are_refused_with_the_first_wrong_line(self) -> None:
        """Catches the right number of rows on the wrong dates: two days swapped, a day twice, an unreadable cell."""
        table = _hours_of(2019, 2020)
        first_day, second_day = table.iloc[8760:8784], table.iloc[8784:8808]
        rest = table.iloc[8808:]
        for days, line, day_due in (((second_day, first_day), 8764, 1), ((first_day, first_day), 8788, 2)):
            broken = pd.concat([table.iloc[:8760], *days, rest], ignore_index=True)
            with pytest.raises(ValueError, match=f"in its column 'day' in line {line}, where {day_due} is due, for the row of 0{day_due} January 00:00"):
                self.rows_of(broken, 2020)
            assert len(self.rows_of(broken, 2019)) == 8760
        unreadable = table.astype({"hour": object})
        unreadable.loc[8765, "hour"] = "?"
        with pytest.raises(ValueError, match=r"'\?' in its column 'hour' in line 8769"):
            self.rows_of(unreadable, 2020)

    @pytest.mark.parametrize("weather_year", ["2019", 2019.0, True])
    def test_a_weather_year_that_is_no_whole_number_is_refused_as_such(self, weather_year: Any) -> None:
        """Catches the text 2019 reported as missing from a file that has 2019, and a type error from the calendar."""
        with pytest.raises(ValueError, match="weather_year has to be an int such as 2019, not"):
            self.rows_of(_hours_of(2019), weather_year)


@pytest.mark.base
class TestOnCalendar:
    """:meth:`WeatherYearSelection.on_calendar` and :meth:`WeatherYearSelection.interpolated_on_calendar`."""

    @pytest.mark.parametrize("year", [2019, 2020])
    def test_same_year_is_the_identity(self, year: int) -> None:
        """Catches any change of a value or a label when the weather year is the calendar year or is not set."""
        raw = _synthetic_year_frame(year)
        pd.testing.assert_frame_equal(WeatherYearSelection(year, year).on_calendar(raw), raw, check_exact=True)
        assert WeatherYearSelection(year).on_calendar(raw) is raw

    @pytest.mark.parametrize("minutes_offset", [0, 30])
    def test_non_leap_onto_leap_copies_feb_28_to_feb_29_and_keeps_real_dec_31(self, minutes_offset: int) -> None:
        """Catches positional drift after 28 Feb, missing 29 Feb copy, or flat-padded 31 Dec on both anchors."""
        raw = _synthetic_year_frame(2019, minutes_offset=minutes_offset)
        moved = WeatherYearSelection(2020, 2019).on_calendar(raw)

        assert moved.index.equals(_synthetic_year_frame(2020, minutes_offset=minutes_offset).index)
        assert moved.loc["2020-02-29", "T"].tolist() == raw.loc["2019-02-28", "T"].tolist()
        for date in ("01-01", "02-28", "03-01", "12-31"):
            assert moved.loc[f"2020-{date}", "T"].tolist() == raw.loc[f"2019-{date}", "T"].tolist()

    def test_leap_onto_non_leap_drops_feb_29_and_aligns_march_through_december(self) -> None:
        """Catches leftover 29 Feb rows or a 1-day shift from 1 March onward when remapping leap -> 365."""
        raw = _synthetic_year_frame(2024, freq="15min")
        moved = WeatherYearSelection(2021, 2024).on_calendar(raw)

        # The temperature encodes the date without the year, so a frame of 2021 itself is what has to come out.
        pd.testing.assert_frame_equal(moved, _synthetic_year_frame(2021, freq="15min"), check_exact=True)

    def test_leap_onto_leap_preserves_feb_29_verbatim(self) -> None:
        """Catches dropping or overwriting 29 Feb when both W and C are leap years."""
        moved = WeatherYearSelection(2024, 2020).on_calendar(_synthetic_year_frame(2020))
        pd.testing.assert_frame_equal(moved, _synthetic_year_frame(2024), check_exact=True)

    def test_only_a_whole_year_at_a_fixed_offset_is_moved(self) -> None:
        """Catches a frame of another year, one with a gap or a late start, one in a clock with daylight saving, and one of no or one row."""
        raw = _synthetic_year_frame(2019)
        shifted = raw.set_axis(raw.index + pd.Timedelta(days=1), axis="index")
        in_berlin, without_clock = _synthetic_year_frame(2019, tz="Europe/Berlin"), raw.set_axis(raw.index.tz_localize(None), axis="index")
        parts = (raw.iloc[:0], raw.iloc[:1], raw.iloc[[0, 0]], raw.iloc[:-24], raw.drop(index=raw.index[100]))
        for frame in (_synthetic_year_frame(2020), shifted, in_berlin, without_clock, *parts):
            with pytest.raises(ValueError, match="Only a whole year 2019, evenly spaced at a fixed offset from UTC, can be moved onto 2021"):
                WeatherYearSelection(2021, 2019).on_calendar(frame)

    @pytest.mark.parametrize("zone", [zoneinfo.ZoneInfo("Etc/GMT-1"), "UTC"])
    def test_a_fixed_offset_may_be_stated_by_any_time_zone_class(self, zone: Any) -> None:
        """Catches a clock without daylight saving refused because it is no ``datetime.timezone``."""
        moved = WeatherYearSelection(2021, 2019).on_calendar(_synthetic_year_frame(2019, tz=zone))
        pd.testing.assert_frame_equal(moved, _synthetic_year_frame(2021, tz=zone), check_exact=True)

    @pytest.mark.parametrize(
        "calendar_year, weather_year, day_after, temperature_at_2330, irradiance_at_midnight",
        [
            # 28 February ends with the samples 22823 (23:00) and 2 * 22823.5 (23:30). The next day is the copy of
            # 28 February, which begins with 22800 (00:00) and 2 * 22800.5 (00:30), or 1 March with 30100 and 2 * 30100.5.
            (2020, 2019, "02-29", 22811.5, 45624.0),
            (2021, 2020, "03-01", 26461.5, 52924.0),
            (2021, 2019, "03-01", 26461.5, 52924.0),
            (2019, None, "03-01", 26461.5, 52924.0),
        ],
    )
    def test_a_value_after_28_february_lies_between_the_samples_of_the_calendar_year(
        self, calendar_year: int, weather_year: Optional[int], day_after: str, temperature_at_2330: float, irradiance_at_midnight: float
    ) -> None:
        """Catches a half hour beside 29 February that still lies between two samples of the file, and any other changed value."""
        selection = WeatherYearSelection(calendar_year, weather_year)
        samples = _synthetic_year_frame(selection.stamped_year, freq="30min")
        samples.loc[samples.index.minute == 30, "T"] = np.nan
        samples.loc[samples.index.minute == 0, "GHI"] = np.nan
        interpolated = samples.interpolate(method="linear", limit_direction="both")

        moved = selection.interpolated_on_calendar(interpolated, samples)

        assert moved.loc[f"{calendar_year}-02-28 23:30", "T"].item() == temperature_at_2330
        assert moved.loc[f"{calendar_year}-{day_after} 00:00", "GHI"].item() == irradiance_at_midnight
        for date in pd.date_range(f"{calendar_year}-01-01", f"{calendar_year}-12-31"):
            source_date = "02-28" if (date.month, date.day) == (2, 29) and weather_year == 2019 else f"{date:%m-%d}"
            day = moved.loc[f"{date:%Y-%m-%d}"].to_numpy()
            source_day = interpolated.loc[f"{selection.stamped_year}-{source_date}"].to_numpy()
            if f"{date:%m-%d}" == "02-28":
                day, source_day = day[:-1], source_day[:-1]
            if f"{date:%m-%d}" == day_after:
                day, source_day = day[1:], source_day[1:]
            assert np.array_equal(day, source_day), date

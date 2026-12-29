"""Produces the processed weather series that :mod:`hisim.components.weather` simulates from.

What this module produces is one artifact: the full-year frame of thirteen columns -- irradiances, air
temperature, sun position, wind speed, pressure, daily and three-day past outdoor temperature means, and relative
humidity -- read from a weather data file, interpolated to one
minute, aggregated to the simulation's timestep and handed back as a :class:`pandas.DataFrame`. It is the
first producer under ``roadmap/cache_service_spec.md`` (§3, §12), which is why it is a module of its own
rather than a section of the component.

The reason is the #628 cache finding. A fix to
:func:`calculate_direct_normal_irradiance_in_watt_per_square_meter` changed 33 KPIs locally and not a
single one in CI: the processed frame, the corrected DNI included, was cached under
``sha256(config JSON + simulation-parameter key)``, CI restores the cache directory from the previous
run, and a key that says nothing about the code kept serving the old numbers to every golden pair of the
day -- 24 of them then. The
answer the spec chose is not a version constant an author has to remember to bump but a key that carries
a fingerprint of the producer's own source and of its import closure, so that any edit to the code that
computes the frame changes the key by itself. That only works if the closure is small, which is what the
layering rule below buys.

**The DTO contract.** :func:`produce_weather_series` takes exactly one argument, the frozen
:class:`WeatherSeriesInputs`, and is a pure function of it: everything the calculation depends on is a
field, and nothing else is. The data file is identified by the hash of its contents rather than by its
path, so editing a bundled weather file changes the key and moving a checkout does not; the path travels
as a payload field that is excluded from the key material (see :class:`hisim.caching.keys.KeyMaterial`),
paired with the hash that identifies what it points at. Cost, CO2, display and identity fields of
``WeatherConfig`` are not fields here, so renaming a component or repricing a fuel no longer invalidates
a physics result.

**The layering rule.** This module may import numpy, pandas, pvlib and plain values; it may not import
the component base class or the simulator (:class:`hisim.caching.keys.ProducerLayering`
checks it, and ``tests/test_weather_producer.py`` runs the check). Two reasons: the producer stays
callable without a running HiSim, so the prewarm CLI of the spec can fill the cache without simulating;
and every module in the closure is hashed into the key, so importing a frequently edited registry like
``loadtypes`` would throw the weather's cache away on every enum addition. Anything a calculation needs
from the component's world is passed as a plain value through the DTO instead -- which is why
:class:`WeatherDataSourceEnum` lives here and is re-exported by the component.
"""

import csv
import datetime
import functools
import hashlib
import math
import os
from dataclasses import dataclass, field
from enum import Enum, unique
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
import pvlib

from hisim.caching.keys import KeyMaterial
from hisim.components.weather.year_remapping import WeatherYearSelection, YearLayout
from hisim.simulation_day import SimulationDay
from hisim.window_offset import WindowOffset

__authors__ = "Vitor Hugo Bellotto Zago, Noah Pflugradt"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Noah Pflugradt"

""" The functions in this module are at some degree based on the tsib project:

[tsib-kotzur]: Kotzur, Leander, Detlef Stolten, and Hermann-Josef Wagner. Future grid load of the residential building sector.
No. RWTH-2018-231872. Lehrstuhl für Brennstoffzellen (FZ Jülich), 2019.
ID: http://hdl.handle.net/2128/21115
    http://nbn-resolving.org/resolver?verb=redirect&identifier=urn:nbn:de:0001-2019020614

The implementation of the tsib project can be found under the following repository:
https://github.com/FZJ-IEK3-VSA/tsib
"""

#: The name this producer files its artifact under: the ``{component}`` half of the cache key and the
#: prefix of the entry's filename. It names the calculation, not the component instance, so two
#: differently named weather components that read the same file share one entry.
ARTIFACT_KIND: str = "weather_series"


@unique
class WeatherDataSourceEnum(str, Enum):
    """Describes where the weather data is from. Used to choose the correct reading function.

    Every member carries its own name as its value so that a serialized config
    reads ``"DWD_TRY"`` instead of an opaque integer code. Only the member
    identity matters at runtime; nothing in the weather module depends on an
    ordinal.

    It lives in the producer module because the reader choice is part of the calculation and its value
    is key material; ``hisim.components.weather`` re-exports it, so ``weather.WeatherDataSourceEnum``
    keeps working for configurations and system setups.
    """

    DWD_TRY = "DWD_TRY"
    NSRDB = "NSRDB"
    NSRDB_15MIN = "NSRDB_15MIN"
    DWD_10MIN = "DWD_10MIN"
    ERA5 = "ERA5"
    DWD_15MIN = "DWD_15MIN"
    EPW = "EPW"
    OPEN_METEO = "OPEN_METEO"


class WeatherSourceFiles:
    """Which files on disk one configured source path stands for, and what they contain.

    A weather configuration names a source by path, and depending on the data source that path is
    either a file or a stem two files share (the DWD test reference years ship an ``.dat`` and,
    where one has been generated, a ``.csv`` beside it). The cache key must not contain the path --
    it differs between checkouts, containers and the cluster, and a shared cache would then never
    hit -- so what enters the key is :meth:`content_hash`, a hash of the bytes of every file the
    readers may consult. Editing a bundled data file therefore changes every key that depends on it,
    with no version discipline anywhere (spec §3.1).
    """

    #: The suffixes appended to a configured source path, per data source, in the order they are
    #: hashed. The empty string means the path is the file itself.
    SUFFIXES: ClassVar[Mapping[WeatherDataSourceEnum, Tuple[str, ...]]] = {
        WeatherDataSourceEnum.DWD_TRY: (".dat", ".csv"),
        WeatherDataSourceEnum.NSRDB: (".dat",),
        WeatherDataSourceEnum.NSRDB_15MIN: ("",),
        WeatherDataSourceEnum.DWD_10MIN: ("",),
        WeatherDataSourceEnum.DWD_15MIN: ("",),
        WeatherDataSourceEnum.ERA5: ("",),
        WeatherDataSourceEnum.EPW: ("",),
        WeatherDataSourceEnum.OPEN_METEO: ("",),
    }

    #: What a suffix contributes when no file of that name exists. A ``.csv`` beside a DWD test
    #: reference year is optional and changes which branch of the reader runs, so its absence has to
    #: be part of the hash rather than silently skipped.
    ABSENT: ClassVar[str] = "absent"

    @classmethod
    def candidates(cls, data_source: WeatherDataSourceEnum, source_path: str) -> Tuple[Tuple[str, str], ...]:
        """Return the ``(suffix, path)`` pairs the readers of this data source may open.

        Args:
            data_source: the data source the configuration names.
            source_path: the configured path, with or without an extension depending on the source.

        Returns:
            Tuple[Tuple[str, str], ...]: one pair per suffix, in hashing order.

        Raises:
            ValueError: if the data source has no entry in :attr:`SUFFIXES`, which means a member was
                added to the enum without saying which files it reads.
        """
        if data_source not in cls.SUFFIXES:
            raise ValueError(
                f"The weather data source {data_source!r} does not say which files it reads, so its "
                f"content hash cannot be computed; add it to {cls.__name__}.SUFFIXES."
            )
        return tuple((suffix, source_path + suffix) for suffix in cls.SUFFIXES[data_source])

    @classmethod
    def content_hash(cls, data_source: WeatherDataSourceEnum, source_path: str) -> str:
        """Hash the contents of every file this source path stands for.

        Args:
            data_source: the data source the configuration names.
            source_path: the configured path.

        Returns:
            str: a sha256 hex digest over the (suffix, contents) pairs, absent files included by name.

        Raises:
            FileNotFoundError: if none of the candidate files exists. The readers would fail a moment
                later anyway, and hashing nothing would give every unreadable configuration one key.
        """
        digest = hashlib.sha256()
        found = False
        for suffix, path in cls.candidates(data_source, source_path):
            digest.update(suffix.encode("utf-8"))
            digest.update(b"\0")
            if os.path.isfile(path):
                found = True
                with open(path, "rb") as data_file:
                    digest.update(data_file.read())
            else:
                digest.update(cls.ABSENT.encode("utf-8"))
            digest.update(b"\0")
        if not found:
            candidates = ", ".join(path for _, path in cls.candidates(data_source, source_path))
            raise FileNotFoundError(
                f"The weather source {source_path!r} for data source {data_source.value} names no file that "
                f"exists; looked for: {candidates}."
            )
        return digest.hexdigest()

    #: Where the table of each data source begins, how many rows it has per hour, where it declares the year
    #: its rows belong to, and in which columns the rest of the date stands. The hourly NSRDB files count the
    #: hours of a day from 1 to 24; their ``constant_minute_column`` declares the one fixed minute in 0..59 at
    #: which every row in the file is sampled.
    #: A DWD quarter-hourly or ten-minute file of 366 days may be laid onto a year by position too.
    #: ``None`` for a source that declares no year -- a DWD test reference year is a synthetic year of month,
    #: day and hour rows (MEZ) that belongs to no calendar year, and a typical meteorological year in EPW form
    #: stitches months of different years together (and has no column header to read a year from).
    YEAR_COLUMNS: ClassVar[Mapping[WeatherDataSourceEnum, Optional[YearLayout]]] = {
        WeatherDataSourceEnum.DWD_TRY: None,
        WeatherDataSourceEnum.EPW: None,
        WeatherDataSourceEnum.NSRDB: YearLayout(
            "Year", "MM", "DD", "HH", None, skipped_lines=11, rows_per_hour=1, first_hour=1, constant_minute_column="Minute"
        ),
        WeatherDataSourceEnum.NSRDB_15MIN: YearLayout("Year", "Month", "Day", "Hour", "Minute", skipped_lines=2, rows_per_hour=4),
        WeatherDataSourceEnum.DWD_10MIN: YearLayout(
            "year", "month", "day", "hour", "minute", skipped_lines=2, rows_per_hour=6, days_by_position=(365, 366)
        ),
        WeatherDataSourceEnum.DWD_15MIN: YearLayout(
            "year", "month", "day", "hour", "minute", skipped_lines=2, rows_per_hour=4, days_by_position=(365, 366)
        ),
        WeatherDataSourceEnum.ERA5: YearLayout("year", "month", "day", "hour", "minute", skipped_lines=2, rows_per_hour=1),
        WeatherDataSourceEnum.OPEN_METEO: YearLayout("year", "month", "day", "hour", "minute", skipped_lines=2, rows_per_hour=1),
    }

    @classmethod
    def year_layout(cls, data_source: WeatherDataSourceEnum) -> YearLayout:
        """Return how the files of a data source state the year and the date of their rows.

        Args:
            data_source: the data source the configuration names.

        Returns:
            YearLayout: the source's entry in :attr:`YEAR_COLUMNS`.

        Raises:
            ValueError: if the source declares no year, or has no entry.
        """
        layout = cls.YEAR_COLUMNS.get(data_source)
        if layout is None:
            raise ValueError(
                f"The weather data source {data_source.value} declares no calendar data year, so no weather_year can be "
                "selected from its files. Pick a weather file for the climate you want, or leave weather_year unset."
            )
        return layout

    @classmethod
    def data_years(cls, data_source: WeatherDataSourceEnum, source_path: str) -> Optional[FrozenSet[int]]:
        """Return the years the rows of this source's data file declare, or ``None`` if it declares none.

        A run without a weather year lays the file's rows onto the simulated calendar year by position and
        reads no year from it; this is where the file's own year is read, so that such a run can say when
        the two differ. Only the year column is parsed, and the answer is kept per
        ``(path, mtime, size)`` for the life of the process (:func:`_declared_years`), so a second
        weather component, or a second run in the same process, over the same file costs a ``stat``.

        Args:
            data_source: the data source the configuration names.
            source_path: the configured path, with or without an extension depending on the source.

        Returns:
            Optional[FrozenSet[int]]: the distinct years of the file's rows; ``None`` for a source with no
            data year (:attr:`YEAR_COLUMNS`).

        Raises:
            ValueError: if the data source has no entry in :attr:`YEAR_COLUMNS`, or the file lacks the
                year column, holds no year in it or something else than a year.
            FileNotFoundError: if the data file does not exist.
        """
        if data_source not in cls.YEAR_COLUMNS:
            raise ValueError(
                f"The weather data source {data_source!r} does not say where its data year is, so the years "
                f"of its file cannot be read; add it to {cls.__name__}.YEAR_COLUMNS."
            )
        layout = cls.YEAR_COLUMNS[data_source]
        if layout is None:
            return None
        # Every source that declares a year reads exactly one file, the first (and only) candidate.
        _, path = cls.candidates(data_source, source_path)[0]
        status = os.stat(path)
        return _declared_years(path, status.st_mtime_ns, status.st_size, layout)


@functools.lru_cache(maxsize=64)
def _declared_years(path: str, mtime_ns: int, size: int, layout: YearLayout) -> FrozenSet[int]:
    """Read the distinct values of one data file's year column, cached per file state.

    An in-process cache rather than an entry in :mod:`hisim.caching`: the answer is a handful of
    integers, reading one column of the largest shipped file takes a fraction of a second, and a disk
    entry would cost a key, a metadata file and a write for less than it saves. ``mtime_ns`` and
    ``size`` are part of the cache key only, so that a file rewritten in place is read again.

    Args:
        path: the data file.
        mtime_ns: the file's modification time in nanoseconds; key material only.
        size: the file's size in bytes; key material only.
        layout: where the file states its years.

    Returns:
        FrozenSet[int]: the distinct years in the column.

    Raises:
        ValueError: if the file has no such column, or no year in it, or a cell that is no year.
    """
    del mtime_ns, size
    column, skipped_lines = layout.year_column, layout.skipped_lines
    try:
        years = pd.read_csv(path, sep=",", skiprows=skipped_lines, usecols=[column], encoding="utf-8")[column]
    except ValueError as error:
        raise ValueError(
            f"The weather data file {path!r} has no year column {column!r} below its first {skipped_lines} "
            f"lines, which is where its data source declares the year of its rows: {error}"
        ) from error
    declared = frozenset(int(year) for year in layout.years_of(years, path).unique())
    if not declared:
        raise ValueError(f"The year column {column!r} of the weather data file {path!r} holds no year.")
    return declared


@dataclass(frozen=True)
class WeatherSeriesInputs:
    """Everything :func:`produce_weather_series` depends on, and nothing else.

    Every field except :attr:`source_path` and :attr:`weather_year` is key material: two runs whose inputs render to the same
    canonical JSON (:class:`hisim.caching.keys.CanonicalJson`) produce the same frame, on any machine.
    The path is the payload that pairs with :attr:`source_content_hash` -- the producer needs it to open
    the file, the key must not contain it -- and is excluded from the key by
    :attr:`hisim.caching.keys.KeyMaterial.PAYLOAD`. The weather year is paired with the same field: whoever
    makes a request with one passes the hash through :meth:`hash_of_rows`, and a request whose hash names no
    or another weather year is refused. The key of a request without a weather year does not mention it.

    The run's window is not a field. The frame covers the source's whole year whatever the run's start
    and end are, or, with a weather year, the whole of :attr:`year`, and the component takes the run's
    window out of it, so every window of a station at one resolution shares one entry.
    """

    #: Which reader understands the file, and therefore which columns and resampling path apply.
    data_source: WeatherDataSourceEnum

    #: :meth:`WeatherSourceFiles.content_hash` of the data file(s) behind :attr:`source_path`. This is
    #: what identifies the data in the key; the path is not key material. With a weather year it is
    #: ``"<hash> weather_year=2019"`` (:meth:`hash_of_rows`).
    source_content_hash: str

    #: The simulated year. Every reader returns its raw frame with an index starting on the first of
    #: January of this year, and the hourly interpolation reaches back to its 31st of December.
    year: int

    #: The simulation's timestep. Decides whether the one-minute series are aggregated and to what.
    seconds_per_timestep: int

    #: Latitude of the station in degrees, from the data file's own header. Used for the sun position.
    latitude_in_degrees: float

    #: Longitude of the station in degrees, from the data file's own header. Used for the sun position.
    longitude_in_degrees: float

    #: Where the file is on this machine. Payload, not key material: it differs between a checkout, a
    #: container and the cluster while naming the same bytes, which :attr:`source_content_hash` covers.
    source_path: str = field(metadata=KeyMaterial.PAYLOAD)

    #: The year whose rows are taken from the file and laid onto :attr:`year` by date. ``None`` lays the
    #: file's rows onto :attr:`year` by position. Payload: it is in the key through :attr:`source_content_hash`.
    weather_year: Optional[int] = field(default=None, metadata=KeyMaterial.PAYLOAD)

    #: What stands between the hash of the file and the weather year in :attr:`source_content_hash`.
    WEATHER_YEAR_IN_HASH: ClassVar[str] = " weather_year="

    def __post_init__(self) -> None:
        """Refuse a request whose key would not tell which rows it reads.

        Raises:
            ValueError: if the weather year is no whole number, or :attr:`source_content_hash` does not name it, or names one
                although none is set.
        """
        WeatherYearSelection(self.year, self.weather_year)  # refuses a weather year that is no whole number
        content_hash = self.source_content_hash.partition(self.WEATHER_YEAR_IN_HASH)[0]
        if self.source_content_hash != self.hash_of_rows(content_hash, self.weather_year):
            raise ValueError(
                f"The source_content_hash {self.source_content_hash!r} does not belong to weather_year={self.weather_year}, so the "
                "weather series would be filed under a wrong key. Build it with WeatherSeriesInputs.hash_of_rows."
            )

    @classmethod
    def hash_of_rows(cls, content_hash: str, weather_year: Optional[int]) -> str:
        """Return what identifies the rows a request reads: the hash of the file and, if one is set, the weather year.

        Example: the hash ``3f0a`` and 2019 give ``"3f0a weather_year=2019"``; without a weather year it stays ``"3f0a"``.

        Args:
            content_hash: :meth:`WeatherSourceFiles.content_hash` of the data file.
            weather_year: the year whose rows are read, or ``None``.

        Returns:
            str: the value for :attr:`source_content_hash`.
        """
        return content_hash if weather_year is None else f"{content_hash}{cls.WEATHER_YEAR_IN_HASH}{weather_year}"


class RelativeHumidity:
    """The outdoor relative humidity every reader delivers, and the check every delivered series passes.

    The relative humidity is the water vapour pressure of the outdoor air as a share of its saturation
    pressure over water at the air temperature, in percent: 0 is dry air, 100 is saturated air. Every
    data source carries it in its file, under its own column name (:attr:`FILE_COLUMNS`), and every
    reader renames that column to :attr:`COLUMN`. Example: row 1 of a DWD test reference year with
    ``RF`` = 88 delivers 88.0 in the hour it stands for.

    Where each source's humidity comes from:

    - ``DWD_TRY``: the ``RF`` column of the test reference year itself.
    - ``NSRDB`` and ``NSRDB_15MIN``: a ``Relative Humidity`` column from the same data set, site and
      period as the other columns of the file: NSRDB's Meteosat Prime Meridian data of 2019, and for the
      Seville file, which is a PVGIS typical year, that year's humidity.
    - ``DWD_10MIN`` and ``DWD_15MIN``: ``RF_10`` of the DWD ten-minute air temperature product, combined
      over the stations exactly as the file's temperature is.
    - ``ERA5``: the ``relative_humidity`` column of the export; ERA5 publishes the 2 m dew point, from
      which the export computes it.
    - ``OPEN_METEO``: the ``relative_humidity`` column, Open-Meteo's own ``relative_humidity_2m``.
    - ``EPW``: field 9 of every hourly record, which the EnergyPlus weather format names
      ``Relative Humidity``; the file has no column header, the reader names the fields.

    The provenance of the shipped files is in ``hisim/inputs/weather/humidity_provenance.md`` and, for
    ``OPEN_METEO``, in ``hisim/inputs/weather/open_meteo/README.md``.

    An hourly source is padded back to midnight with its first humidity sample, not with the zero the
    other columns get (:func:`interpolate`).

    A file without the column, or with a value that is missing or outside 0 to 100, is refused: the
    humidity feeds the defrosting of an air-source heat pump, and a fabricated series would change its
    efficiency without anyone noticing.
    """

    #: The column name of the relative humidity in the raw frame and in the produced frame.
    COLUMN: ClassVar[str] = "relative_humidity_in_percent"

    #: The lowest relative humidity a source may deliver: perfectly dry air.
    MINIMUM_IN_PERCENT: ClassVar[float] = 0.0

    #: The highest relative humidity a source may deliver: saturated air.
    MAXIMUM_IN_PERCENT: ClassVar[float] = 100.0

    #: The name of the relative humidity column in each data source's file, as its reader finds it.
    FILE_COLUMNS: ClassVar[Mapping[WeatherDataSourceEnum, str]] = {
        WeatherDataSourceEnum.DWD_TRY: "RF",
        WeatherDataSourceEnum.NSRDB: "Relative Humidity",
        WeatherDataSourceEnum.NSRDB_15MIN: "Relative Humidity",
        WeatherDataSourceEnum.DWD_10MIN: "relative_humidity",
        WeatherDataSourceEnum.DWD_15MIN: "relative_humidity",
        WeatherDataSourceEnum.ERA5: "relative_humidity",
        WeatherDataSourceEnum.OPEN_METEO: "relative_humidity",
        WeatherDataSourceEnum.EPW: "Relative Humidity",
    }

    @classmethod
    def checked(cls, raw_data: pd.DataFrame, inputs: WeatherSeriesInputs) -> pd.DataFrame:
        """Return the raw frame with its relative humidity as floats, refusing a series that is not one.

        Example: a DWD ten-minute file written before the humidity was added has no
        ``relative_humidity`` column and is refused with the name of the file and of the column.

        Args:
            raw_data: the raw frame a reader returned, with the humidity renamed to :attr:`COLUMN`.
            inputs: the calculation's inputs; supply the data source and the file for the message.

        Returns:
            pd.DataFrame: the same frame, its :attr:`COLUMN` converted to float.

        Raises:
            ValueError: if the frame has no humidity column, or a value of it is missing or outside
                :attr:`MINIMUM_IN_PERCENT` to :attr:`MAXIMUM_IN_PERCENT`.
        """
        file_column = cls.FILE_COLUMNS[inputs.data_source]
        if cls.COLUMN not in raw_data.columns:
            raise ValueError(
                f"The weather file {inputs.source_path!r} ({inputs.data_source.value}) has no relative humidity "
                f"column {file_column!r}. Every weather source publishes the outdoor relative humidity; add the "
                "column from the file's own upstream source (see hisim/inputs/weather/humidity_provenance.md)."
            )
        humidity = raw_data[cls.COLUMN].astype(float)
        outside = humidity.isna() | (humidity < cls.MINIMUM_IN_PERCENT) | (humidity > cls.MAXIMUM_IN_PERCENT)
        if outside.any():
            raise ValueError(
                f"The relative humidity column {file_column!r} of the weather file {inputs.source_path!r} "
                f"({inputs.data_source.value}) is missing or outside {cls.MINIMUM_IN_PERCENT} to "
                f"{cls.MAXIMUM_IN_PERCENT} % at {int(outside.sum())} of {len(humidity)} rows, the first at "
                f"{humidity.index[outside][0]} with {humidity[outside].iloc[0]!r}."
            )
        raw_data[cls.COLUMN] = humidity
        return raw_data


#: The raw columns every reader provides and the producer carries forward to one-minute resolution.
RAW_COLUMNS: Tuple[str, ...] = ("DNI", "T", "DHI", "GHI", "Wspd", "Pressure", RelativeHumidity.COLUMN)

#: Data sources that arrive at a resolution finer than an hour: their columns are resampled to one
#: minute and linearly interpolated in place. The hourly sources go through :func:`interpolate`, which
#: additionally pads the year's two open ends before interpolating.
SUB_HOURLY_SOURCES: FrozenSet[WeatherDataSourceEnum] = frozenset(
    {
        WeatherDataSourceEnum.NSRDB_15MIN,
        WeatherDataSourceEnum.DWD_10MIN,
        WeatherDataSourceEnum.DWD_15MIN,
        WeatherDataSourceEnum.ERA5,
        WeatherDataSourceEnum.OPEN_METEO,
    }
)

#: The columns of the produced frame, in the order the component and the cached CSV expect them.
PRODUCED_COLUMNS: Tuple[str, ...] = (
    "DNI",
    "DHI",
    "GHI",
    "t_out",
    "altitude",
    "azimuth",
    "apparent_zenith",
    "Wspd",
    "Pressure",
    "DNIextra",
    "t_out_daily_average",
    "t_out_previous_three_days_average",
    RelativeHumidity.COLUMN,
)

#: How many finished whole days (72 h) form the past-only outdoor temperature mean that decides the heating season,
#: dimensionless. The three-day window damps a single cool day as a building's thermal inertia and a controller's
#: damped outside temperature do, and keeps every day after day 0 free of hours that have not happened yet.
#: Source: owner decision of 2026-12-10.
PREVIOUS_DAYS_AVERAGE_WINDOW_IN_DAYS: int = 3

#: The widest UTC offset a weather file's header can plausibly state, in hours. Real zones run
#: from UTC-12 to UTC+14; a numeric value beyond +/-14 is a corrupt or foreign header, not a clock.
MAX_TIME_ZONE_OFFSET_IN_HOURS: float = 14.0

#: How far German standard time (MEZ) is ahead of UTC, in hours. The DWD's ten-minute and quarter-hourly files are of
#: German stations and stand in UTC, which their headers do not say.
GERMAN_STANDARD_TIME_OFFSET_IN_HOURS: float = 1.0


class ProducedFrame:
    """What the produced frame carries besides its columns: the name of its index.

    The index is each row's label in the source's standard time (:func:`timestep_labels`). It is also
    the first column of the cached CSV, under this name, so a cache hit gets the same labels back.
    """

    #: The name of the produced frame's index and of the cached CSV's first column.
    INDEX_NAME: ClassVar[str] = "standard_time"


def produce_weather_series(inputs: WeatherSeriesInputs) -> pd.DataFrame:
    """Produce the full-year weather frame the component simulates from.

    Reads the configured data file, brings every column to one-minute resolution, computes the sun
    position and the extraterrestrial irradiance for that index, aggregates everything to the
    simulation's timestep and adds the running daily average of the air temperature. The result is a
    pure function of ``inputs``; it is what the cache stores under the key built from them.

    Args:
        inputs: the calculation's inputs.

    Returns:
        pd.DataFrame: one row per timestep of the simulated year, with the columns of
            :data:`PRODUCED_COLUMNS`, indexed by each row's label in the source's standard time
            (:func:`timestep_labels`). The labels are what a run's window is looked up in.
    """
    raw_data = read_source_data(inputs)
    # todo: check if this should indeed be daily resample or if another time frequency would be needed.
    one_minute = resample_to_one_minute(raw_data, inputs)
    index = one_minute["DNI"].index
    # The extraterrestrial irradiance is needed by the Perez diffuse-irradiance models downstream.
    dni_extra = pd.Series(pvlib.irradiance.get_extra_radiation(index), index=index)  # type: ignore
    solar_position = pvlib.solarposition.get_solarposition(  # type: ignore
        index, inputs.latitude_in_degrees, inputs.longitude_in_degrees
    )
    columns = dict(one_minute)
    columns["DNIextra"] = dni_extra
    columns["altitude"] = solar_position["elevation"]
    columns["azimuth"] = solar_position["azimuth"]
    columns["apparent_zenith"] = solar_position["apparent_zenith"]
    per_timestep = aggregate_to_timestep(columns, inputs.seconds_per_timestep)
    labels = timestep_labels(one_minute["DNI"], inputs.seconds_per_timestep)
    temperature_list = per_timestep["T"]
    daily_average = calculate_daily_average_outside_temperature(
        temperature_list=temperature_list, seconds_per_timestep=inputs.seconds_per_timestep
    )
    previous_three_days_average = calculate_previous_three_days_average_outside_temperature(
        temperature_list=temperature_list, seconds_per_timestep=inputs.seconds_per_timestep
    )
    series = [
        per_timestep["DNI"],
        per_timestep["DHI"],
        per_timestep["GHI"],
        temperature_list,
        per_timestep["altitude"],
        per_timestep["azimuth"],
        per_timestep["apparent_zenith"],
        per_timestep["Wspd"],
        per_timestep["Pressure"],
        per_timestep["DNIextra"],
        daily_average,
        previous_three_days_average,
        per_timestep[RelativeHumidity.COLUMN],
    ]
    return pd.DataFrame(np.transpose(series), columns=list(PRODUCED_COLUMNS), index=labels)


def read_source_data(inputs: WeatherSeriesInputs) -> pd.DataFrame:
    """Read the raw weather file with the reader its data source names.

    Based on the tsib project @[tsib-kotzur] (Check header)

    Args:
        inputs: the calculation's inputs; supplies the path, the year and the weather year.

    Returns:
        pd.DataFrame: the raw frame, indexed by time at the file's own resolution, with the relative
        humidity checked by :meth:`RelativeHumidity.checked`.

    Raises:
        ValueError: if no reader is registered for the data source, or the file's relative humidity is
            missing or out of range, or a weather year is set and the source declares no year
            (:meth:`WeatherSourceFiles.year_layout`) or its file does not hold that year whole
            (:meth:`WeatherYearSelection.rows_of`).
    """
    filepath = inputs.source_path
    weather_year = inputs.weather_year
    if weather_year is not None:
        WeatherSourceFiles.year_layout(inputs.data_source)  # refuses a source without a year
    if inputs.data_source == WeatherDataSourceEnum.NSRDB:
        raw_data = read_nsrdb_data(filepath, inputs.year, weather_year=weather_year)
    elif inputs.data_source == WeatherDataSourceEnum.DWD_TRY:
        raw_data = read_dwd_try_data(filepath, inputs.year)
    elif inputs.data_source == WeatherDataSourceEnum.NSRDB_15MIN:
        raw_data = read_nsrdb_15min_data(filepath, inputs.year, weather_year=weather_year)
    elif inputs.data_source == WeatherDataSourceEnum.DWD_10MIN:
        raw_data = read_dwd_10min_data(filepath, inputs.year, weather_year=weather_year)
    elif inputs.data_source == WeatherDataSourceEnum.DWD_15MIN:
        raw_data = read_dwd_15min_data(filepath, inputs.year, weather_year=weather_year)
    elif inputs.data_source in (WeatherDataSourceEnum.ERA5, WeatherDataSourceEnum.OPEN_METEO):
        raw_data = read_era5_data(filepath, inputs.year, data_source=inputs.data_source, weather_year=weather_year)
    elif inputs.data_source == WeatherDataSourceEnum.EPW:
        raw_data = read_epw_data(filepath, inputs.year)
    else:
        raise ValueError(f"Unsupported weather data source: {inputs.data_source}")
    return RelativeHumidity.checked(raw_data, inputs)


def resample_to_one_minute(raw_data: pd.DataFrame, inputs: WeatherSeriesInputs) -> Dict[str, pd.Series]:
    """Bring every raw column to a one-minute index by linear interpolation.

    The sub-hourly sources are interpolated between their own samples, and the last sample is held to the
    end of the interval it starts (:func:`hold_last_sample`). The hourly ones go through
    :func:`interpolate`, which first pads the series at both ends of the year so that the
    interpolation covers the whole of it. The relative humidity and the station pressure are padded at
    midnight with their first sample, not with zero: a humidity of 0 % or a pressure of 0 Pa is no outdoor
    air, and the heat pump's defrost refuses a pressure of 0 Pa in its first step.

    Args:
        raw_data: the raw frame from :func:`read_source_data`.
        inputs: the calculation's inputs; supplies the data source and the year.

    Returns:
        Dict[str, pd.Series]: one one-minute series per column of :data:`RAW_COLUMNS`.
    """
    if inputs.data_source in SUB_HOURLY_SOURCES:
        return {
            column: hold_last_sample(raw_data[column]).resample("1min").asfreq().interpolate(method="linear")
            for column in RAW_COLUMNS
        }
    return {
        column: interpolate(
            raw_data[column], inputs.year, pad_start_with_first_sample=column in (RelativeHumidity.COLUMN, "Pressure")
        )
        for column in RAW_COLUMNS
    }


def hold_last_sample(samples: pd.Series) -> pd.Series:
    """Return an evenly spaced series with its last value repeated in the last minute of that value's interval.

    A sample stands for the interval it starts, so a year of samples covers the whole year. Interpolation alone
    ends at the last sample and leaves the rest of its interval out. Example: a quarter-hourly year ends with the
    sample of 31 December 23:45; the value is repeated at 23:59, and the one-minute series has all 525 600 minutes.

    Args:
        samples: the series, indexed at one constant spacing of more than a minute, with at least two samples.

    Returns:
        pd.Series: the series with one sample more.
    """
    end_of_last_interval = samples.index[-1] + (samples.index[-1] - samples.index[-2]) - pd.Timedelta(minutes=1)
    return pd.concat([samples, pd.Series([samples.iloc[-1]], index=[end_of_last_interval])])


def aggregate_to_timestep(columns: Mapping[str, pd.Series], seconds_per_timestep: int) -> Dict[str, List[float]]:
    """Average the one-minute series over the simulation's timestep, as plain lists.

    A timestep of one minute is already the resolution of the series, so they are handed over as they
    are -- except the wind speed, which is resampled in that case too. On an already-minutely series
    that is a no-op; it is kept because dropping it would be a numeric change rather than an
    extraction, and this module's job was to move the calculation, not to alter it.

    Args:
        columns: the one-minute series, keyed by column name.
        seconds_per_timestep: the simulation's timestep.

    Returns:
        Dict[str, List[float]]: one list of values per column.
    """
    if seconds_per_timestep != 60:
        rule = str(seconds_per_timestep) + "s"
        return {name: series.resample(rule).mean().tolist() for name, series in columns.items()}
    aggregated = {name: series.tolist() for name, series in columns.items()}
    aggregated["Wspd"] = columns["Wspd"].resample(str(seconds_per_timestep) + "s").mean().tolist()
    return aggregated


def timestep_labels(one_minute_series: pd.Series, seconds_per_timestep: int) -> pd.DatetimeIndex:
    """Return the label of every row of the produced frame, in the source's standard time.

    The rows are those :func:`aggregate_to_timestep` makes: the one-minute series itself at a timestep
    of 60 s, and its resampling bins otherwise. Each label is the start of its row, without time zone,
    in the standard time of the zone the source's index carries (:meth:`WindowOffset.standard_time_labels`).
    Example: the hourly rows of an Aachen test reference year are labelled 2021-01-01 00:00, 01:00, ...
    and the row of 1 July 01:00 summer time is labelled 2021-07-01 00:00.

    Args:
        one_minute_series: one of the one-minute series, all of which share one index.
        seconds_per_timestep: the simulation's timestep.

    Returns:
        pd.DatetimeIndex: one label per produced row, named ``standard_time``.
    """
    if seconds_per_timestep != 60:
        index = one_minute_series.resample(str(seconds_per_timestep) + "s").mean().index
    else:
        index = one_minute_series.index
    labels = WindowOffset.standard_time_labels(pd.DatetimeIndex(index))
    return labels.set_names(ProducedFrame.INDEX_NAME)


def interpolate(pd_database: Any, year: int, pad_start_with_first_sample: bool = False) -> Any:
    """Interpolates a time series to one minute, padding the year's first and last hour.

    Each hourly source stamps every hour at one fixed minute within the hour (carried by the series' index,
    for example 00:30 to 23:30 or any other constant minute in 0..59) in the station's time zone. The padding
    places midnight and 23:59 of that zone (Berlin for the German test reference years, a fixed UTC offset for
    the hourly NSRDB files and an EPW) whenever the series does not already start at midnight or end at minute
    59, so the one-minute series always runs from the station's own 1 January 00:00 to the last minute of its
    final hour. A zero is prepended at midnight (the first sample instead when ``pad_start_with_first_sample``
    is set: a zero is the irradiance of the night before, but a relative humidity of zero would be air drier
    than any outdoor air, and a pressure of zero no air at all), and the last sample is repeated at minute 59
    of the hour it stands for, which for a source that covers the year is the year's last minute, 23:59. The
    end padding never reaches past that hour: a source of 365 days laid onto a leap year ends on 30 December,
    and padding it to 31 December would invent a day of weather the source does not have. Such a source ends on
    30 December, and a window that needs 31 December is refused when it is looked up. Rows laid by date
    (:meth:`WeatherYearSelection.on_calendar`) cover 31 December too.

    Args:
        pd_database: the hourly series.
        year: the simulated year.
        pad_start_with_first_sample: pad midnight with the series' first sample rather than with zero.

    Returns:
        Any: the one-minute series.
    """
    station_zone = pd_database.index.tz
    start_of_year = pd.Timestamp(datetime.datetime(year, 1, 1, 0, 0), tz=station_zone)
    end_of_year = pd.Timestamp(datetime.datetime(year, 12, 31, 23, 59), tz=station_zone)
    last_timestamp = pd_database.index[-1]
    end_of_last_hour = min(end_of_year, last_timestamp.replace(minute=59))
    pads = []
    if start_of_year < pd_database.index[0]:
        start_value = float(pd_database.iloc[0]) if pad_start_with_first_sample else 0.0
        pads.append(pd.Series([start_value], index=[start_of_year]))
    if end_of_last_hour > last_timestamp:
        pads.append(pd.Series([pd_database.iloc[-1]], index=[end_of_last_hour]))
    if pads:
        pd_database = pd.concat([pd_database, *pads]).sort_index()
    return pd_database.resample("1min").asfreq().interpolate(method="linear")


def calculate_daily_average_outside_temperature(
    temperature_list: List[float], seconds_per_timestep: int
) -> List[float]:
    """Calculate the daily average outside temperatures.

    The series is cut into blocks of one day and each block's mean is broadcast over the timesteps of
    that block. The loop this replaces computed the same mean once per timestep instead of once per
    block -- for a minutely year, 1440 times over -- and took 19.4 s of the producer's runtime on a
    cache miss, against 21 ms here, for a result that is identical value for value (verified
    elementwise over the real Aachen year at one minute, a quarter hour and an hour, over a year with
    an incomplete last day, and over spans shorter than a day: largest difference 0.0).

    Args:
        temperature_list: the air temperature per timestep.
        seconds_per_timestep: the simulation's timestep.

    Returns:
        List[float]: one average per timestep, held constant within a day.

    The block is one day of the run, :meth:`SimulationDay.timesteps_per_day` timesteps long -- the
    same exact number the window contract makes whole and the single-day chart slices by. For every
    step the contract accepts it equals the ``int(24 * 3600 / seconds_per_timestep)`` used before, so
    no average changes.

    Raises:
        ValueError: if the timestep does not divide a day of 86400 s -- among them every timestep
            longer than a day, which leaves no block to average. The loop this replaces returned a
            series of NaN for a step longer than a day, which the building would have simulated with,
            and averaged blocks that were not days for a step that does not divide one.
    """
    timestep_24h = SimulationDay.timesteps_per_day(seconds_per_timestep)
    if not temperature_list:
        return []
    temperatures = np.asarray(temperature_list, dtype=float)
    # Which block each timestep takes its average from. The loop this replaces appended the running
    # block's average and only then advanced its start index, so the timestep at a block boundary is
    # the last timestep of the block before it rather than the first of the next one, and the very
    # first timestep has no earlier block to belong to. That off-by-one is reproduced rather than
    # tidied away: this series is a simulation input, and every golden reference in the repository was
    # computed with it.
    block_of_timestep = np.maximum(np.arange(temperatures.size) - 1, 0) // timestep_24h
    blocks = int(block_of_timestep[-1]) + 1
    # Every block but a possibly incomplete last one has the same width, so their means are one reshape
    # and one reduction along it; the last one averages what it has, as the loop did.
    complete_blocks = min(blocks, temperatures.size // timestep_24h)
    block_average = np.empty(blocks, dtype=float)
    if complete_blocks:
        block_average[:complete_blocks] = (
            temperatures[: complete_blocks * timestep_24h].reshape(complete_blocks, timestep_24h).mean(axis=1)
        )
    if blocks > complete_blocks:
        block_average[complete_blocks] = temperatures[complete_blocks * timestep_24h:].mean()
    daily_averages: List[float] = block_average[block_of_timestep].tolist()
    return daily_averages


def calculate_previous_three_days_average_outside_temperature(
    temperature_list: List[float],
    seconds_per_timestep: int,
    lookback_days: int = PREVIOUS_DAYS_AVERAGE_WINDOW_IN_DAYS,
) -> List[float]:
    """Return the mean outdoor temperature of up to ``lookback_days`` finished days before each calendar day, in °C.

    Unlike :func:`calculate_daily_average_outside_temperature`, this series has no one-step shift: every step of
    calendar day ``d`` carries the same value. Day 0 (the first day of the weather year, which has no earlier day)
    uses its own mean; day 1 uses day 0; day 2 uses the mean of days 0 and 1; every day ``d >= 3`` uses the mean of
    days ``d - 3``, ``d - 2`` and ``d - 1`` (72 h, past only). Because the series is computed over the full weather
    year before a run slices its window, a mid-year start (such as 1 July) reads the real three finished days before
    it (28--30 June) and matches a full-year run on every day.

    Args:
        temperature_list: The air temperature per timestep over the weather year, in °C.
        seconds_per_timestep: The simulation's timestep, in s.
        lookback_days: How many finished whole days before day ``d`` are averaged, at least 1.

    Returns:
        List[float]: One past-only multi-day mean per timestep, held constant within each calendar day.

    Raises:
        ValueError: If ``seconds_per_timestep`` does not divide a day of 86400 s, or if ``lookback_days < 1``.
    """
    timestep_24h = SimulationDay.timesteps_per_day(seconds_per_timestep)
    if lookback_days < 1:
        raise ValueError(f"The lookback window must be at least 1 day, got {lookback_days!r}.")
    if not temperature_list:
        return []
    temperatures = np.asarray(temperature_list, dtype=float)
    day_of_timestep = np.arange(temperatures.size) // timestep_24h
    days = int(day_of_timestep[-1]) + 1
    complete_days = min(days, temperatures.size // timestep_24h)
    day_average = np.empty(days, dtype=float)
    if complete_days:
        day_average[:complete_days] = (
            temperatures[: complete_days * timestep_24h].reshape(complete_days, timestep_24h).mean(axis=1)
        )
    if days > complete_days:
        day_average[complete_days] = temperatures[complete_days * timestep_24h :].mean()
    previous_average = np.empty(days, dtype=float)
    previous_average[0] = day_average[0]
    for day_index in range(1, days):
        start_day = max(0, day_index - lookback_days)
        previous_average[day_index] = float(day_average[start_day:day_index].mean())
    averages: List[float] = previous_average[day_of_timestep].tolist()
    return averages


class StationHeader:
    """Where each weather file format names its station and coordinates, and how to read them by name.

    Every format states the station in a header, under labels of its own: the CSV exports (NSRDB
    15-minute, DWD 10- and 15-minute, ERA5, Open-Meteo) in a first row of column names over a second row of values,
    the ``.dat`` files of the DWD test reference years and the hourly NSRDB data in ``label : value``
    lines. The header is read by those labels and never by position, because the formats do not agree
    on an order: the DWD and ERA5 exports put the longitude before the latitude, and a reader that took
    the second column for the latitude computed the sun position of Düsseldorf near 6°N / 50.8°E.
    """

    #: Per CSV format, the column names of the station's name, latitude and longitude, in that order.
    CSV_COLUMNS: ClassVar[Mapping[WeatherDataSourceEnum, Tuple[str, str, str]]] = {
        WeatherDataSourceEnum.NSRDB_15MIN: ("Location ID", "Latitude", "Longitude"),
        WeatherDataSourceEnum.DWD_10MIN: ("location", "latitude", "longitude"),
        WeatherDataSourceEnum.DWD_15MIN: ("location", "latitude", "longitude"),
        WeatherDataSourceEnum.ERA5: ("location", "latitude", "longitude"),
        WeatherDataSourceEnum.OPEN_METEO: ("location", "latitude", "longitude"),
    }

    #: The labels of the station's name, latitude and longitude in a ``.dat`` header (German: place,
    #: degree of latitude, degree of longitude).
    DAT_LABELS: ClassVar[Tuple[str, str, str]] = ("Ort", "Breitengrad", "Längengrad")

    #: The fields of the first line of an EnergyPlus weather file (EPW), the ``LOCATION`` line, in the
    #: order the format states them: the keyword, the city, the state, the country, the data source,
    #: the WMO station number, the latitude and the longitude in degrees, the time zone in hours from
    #: UTC and the elevation in m.
    EPW_LOCATION_FIELDS: ClassVar[Tuple[str, ...]] = (
        "LOCATION",
        "City",
        "State",
        "Country",
        "Data Source",
        "WMO",
        "Latitude",
        "Longitude",
        "Time Zone",
        "Elevation",
    )

    #: The fields of :attr:`EPW_LOCATION_FIELDS` that hold the station's name, latitude and longitude.
    EPW_LABELS: ClassVar[Tuple[str, str, str]] = ("City", "Latitude", "Longitude")

    #: How many lines of a ``.dat`` file the header is looked for in: those above the table of an hourly NSRDB file. The header
    #: of a test reference year is longer, but its station block is at the top too.
    DAT_HEADER_LINES: ClassVar[int] = WeatherSourceFiles.year_layout(WeatherDataSourceEnum.NSRDB).skipped_lines

    @classmethod
    def read(cls, filepath: str, source_enum: WeatherDataSourceEnum) -> Dict[str, Any]:
        """Read the station's name, latitude and longitude from the header of a weather file.

        Example: the DWD 15-minute file of Düsseldorf, whose header is ``location,longitude,latitude``
        over ``Duesseldorf,6.7686,51.296``, yields ``{"name": "Duesseldorf", "latitude": 51.296,
        "longitude": 6.7686}``.

        Args:
            filepath: the configured source path: the file itself for the CSV formats, the stem of the
                ``.dat`` for the others.
            source_enum: the data source, which decides the header's layout and labels.

        Returns:
            Dict[str, Any]: ``name`` (str), ``latitude`` and ``longitude`` (float, in degrees).

        Raises:
            ValueError: if the header lacks one of the labels; the message names it.
        """
        if source_enum == WeatherDataSourceEnum.EPW:
            header = cls.read_epw_header(filepath)
            labels = cls.EPW_LABELS
        elif source_enum in cls.CSV_COLUMNS:
            header = cls.read_csv_header(filepath)
            labels = cls.CSV_COLUMNS[source_enum]
        else:
            filepath = filepath + ".dat"
            header = cls.read_dat_header(filepath)
            labels = cls.DAT_LABELS
        name_label, latitude_label, longitude_label = labels
        for label in labels:
            if label not in header:
                raise ValueError(
                    f"The weather file {filepath} ({source_enum.value}) states no '{label}' in its header; "
                    f"it has {sorted(header)}."
                )
        return {
            "name": header[name_label],
            "latitude": float(header[latitude_label]),
            "longitude": float(header[longitude_label]),
        }

    @classmethod
    def read_csv_header(cls, filepath: str) -> Dict[str, str]:
        """Pair the column names of a CSV file's first row with the values of its second.

        Args:
            filepath: the CSV file.

        Returns:
            Dict[str, str]: each column name with its value, as the file spells it.
        """
        with open(filepath, encoding="utf-8") as csvfile:
            rows = csv.reader(csvfile)
            names = next(rows, [])
            values = next(rows, [])
        return dict(zip(names, values, strict=False))

    @classmethod
    def read_dat_header(cls, filepath: str) -> Dict[str, str]:
        """Read the ``label : value`` lines at the top of a ``.dat`` file.

        A byte order mark before the first label and the tabs and spaces around the colon are dropped. If a label stands
        there twice, the first one counts.

        Args:
            filepath: the ``.dat`` file.

        Returns:
            Dict[str, str]: each label with its value, as the file spells it.
        """
        header: Dict[str, str] = {}
        with open(filepath, encoding="utf-8-sig") as file_stream:
            for _, line in zip(range(cls.DAT_HEADER_LINES), file_stream, strict=False):
                label, separator, value = line.partition(":")
                if separator:
                    header.setdefault(label.strip(), value.strip())
        return header

    @classmethod
    def read_epw_header(cls, filepath: str) -> Dict[str, str]:
        """Read the ``LOCATION`` line of an EPW file, its first line, under the field names of the format.

        Example: ``LOCATION,DENVER INTL AP,CO,USA,TMY3,725650,39.83,-104.65,-7.0,1650.0`` yields
        ``"City": "DENVER INTL AP"``, ``"Latitude": "39.83"``, ``"Longitude": "-104.65"``,
        ``"Time Zone": "-7.0"`` and ``"Elevation": "1650.0"``, every value as the file spells it.

        Args:
            filepath: the EPW file.

        Returns:
            Dict[str, str]: each field of :attr:`EPW_LOCATION_FIELDS` with its value.

        Raises:
            ValueError: if the first line is not a ``LOCATION`` line with the format's ten fields.
        """
        with open(filepath, encoding="utf-8") as epw_file:
            values = [value.strip() for value in next(csv.reader(epw_file), [])]
        if len(values) != len(cls.EPW_LOCATION_FIELDS) or values[0] != cls.EPW_LOCATION_FIELDS[0]:
            raise ValueError(
                f"The weather file {filepath} (EPW) does not start with a LOCATION line of "
                f"{len(cls.EPW_LOCATION_FIELDS)} fields, as the EPW format requires; its first line is {values}."
            )
        return dict(zip(cls.EPW_LOCATION_FIELDS, values, strict=True))


def get_coordinates(filepath: str, source_enum: WeatherDataSourceEnum) -> Dict[str, Any]:
    """Read the station name and its coordinates from the header of a weather data file.

    The header is read by its labels (:class:`StationHeader`), so a format that lists the longitude
    before the latitude yields each under its own name.

    Args:
        filepath: the configured source path.
        source_enum: the data source, which decides where in the file the header is and how it is labelled.

    Returns:
        Dict[str, Any]: ``name``, ``latitude`` and ``longitude``, the coordinates in degrees.

    Raises:
        ValueError: if the header lacks the station's name, latitude or longitude.
    """
    return StationHeader.read(filepath, source_enum)


def read_station_coordinates(filepath: str) -> Tuple[Any, Any]:
    """Read a station's own coordinates from the second row of its data file.

    The ten-minutely and quarter-hourly DWD exports and the ERA5 one share a header: the first row
    names the columns and the second carries the station's metadata under those names.

    Args:
        filepath: the data file.

    Returns:
        Tuple[Any, Any]: longitude and latitude in degrees, as the file spells them.
    """
    location = pd.read_csv(  # type: ignore
        filepath,
        nrows=1,
        skiprows=1,
        header=None,
        names=pd.read_csv(filepath, nrows=1).columns,
    )
    return location["longitude"][0], location["latitude"][0]


def read_dwd_try_data(filepath: str, year: int) -> pd.DataFrame:
    """Reads the DWD Test Reference Year (TRY) data.

    Args:
        filepath: the source path without extension; ``.dat`` holds the header, and a ``.csv`` beside
            it, when one exists, holds a series whose DNI has already been computed.
        year: the simulated year.

    Returns:
        pd.DataFrame: the hourly raw frame.
    """
    # get the geoposition
    with open(filepath + ".dat", encoding="utf-8") as file_stream:
        lines = file_stream.readlines()
        lat_in_degrees = float(lines[1][20:37])
        lon_in_degrees = float(lines[2][15:30])
    # check if time series data already exists as .csv with DNI
    if os.path.isfile(filepath + ".csv"):
        data = pd.read_csv(filepath + ".csv", index_col=0, parse_dates=True, sep=";", decimal=",")
        data.index = pd.to_datetime(data.index, utc=True).tz_convert("Europe/Berlin")
        data = data.rename(
            columns={RelativeHumidity.FILE_COLUMNS[WeatherDataSourceEnum.DWD_TRY]: RelativeHumidity.COLUMN}
        )
    # else read from .dat and calculate DNI etc.
    else:
        # get data
        data = pd.read_csv(filepath + ".dat", sep=r"\s+", skiprows=list(range(31)))

        data.index = pd.date_range(f"{year}-01-01 00:30:00", periods=8760, freq="h", tz="Europe/Berlin")
        data["GHI"] = data["D"] + data["B"]
        data = data.rename(
            columns={
                "D": "DHI",
                "t": "T",
                "WG": "Wspd",
                "MM": "Month",
                "DD": "Day",
                "HH": "Hour",
                "p": "Pressure",
                "WR": "Wdir",
                RelativeHumidity.FILE_COLUMNS[WeatherDataSourceEnum.DWD_TRY]: RelativeHumidity.COLUMN,
            }
        )

        # calculate direct normal
        data["DNI"] = calculate_direct_normal_irradiance_in_watt_per_square_meter(data["B"], lon_in_degrees, lat_in_degrees)
    return data


class EpwRecord:
    """The layout of an EnergyPlus weather file (EPW): eight header lines, then one record per hour.

    A record is a comma-separated line of 35 fields without a column header, stamped with its year,
    month, day and hour (1 to 24, the hour the record ends). The positions below are the fields the
    reader takes, as the EPW data dictionary numbers them from 1: the dry-bulb temperature (7), the
    relative humidity (9), the station pressure in Pa (10), the global horizontal (14), direct normal
    (15) and diffuse horizontal (16) irradiance in Wh/m² and the wind speed in m/s (22).
    """

    #: The header lines above the first record: LOCATION, DESIGN CONDITIONS, TYPICAL/EXTREME PERIODS,
    #: GROUND TEMPERATURES, HOLIDAYS/DAYLIGHT SAVINGS, two COMMENTS lines and DATA PERIODS.
    HEADER_LINES: ClassVar[int] = 8

    #: The zero-based position of each field the reader takes, under the raw column it becomes.
    COLUMNS: ClassVar[Mapping[str, int]] = {
        "Month": 1,
        "Day": 2,
        "Hour": 3,
        "T": 6,
        RelativeHumidity.COLUMN: 8,
        "Pressure": 9,
        "GHI": 13,
        "DNI": 14,
        "DHI": 15,
        "Wspd": 21,
    }

    #: The records of a typical meteorological year: every hour of a year of 365 days.
    HOURS_PER_YEAR: ClassVar[int] = 8760

    #: The file states the pressure in Pa; the raw frame keeps hPa, as the other readers deliver it.
    PASCAL_PER_HECTOPASCAL: ClassVar[float] = 100.0

    #: A year of 365 days whose day-of-year numbering the records are checked against.
    NON_LEAP_YEAR: ClassVar[int] = 2021


def read_epw_data(filepath: str, year: int) -> pd.DataFrame:
    """Read an EnergyPlus weather file (EPW) as the hourly raw frame, labelled in the station's standard time.

    An EPW holds one record per hour of a year, 8760 for a typical meteorological year, each stamped with
    the hour it ends (1 to 24); the record's values are the hour's means and sums. The reader labels each
    record at the middle of its hour, 00:30 to 23:30, as the German test reference years do (while hourly
    NSRDB files use the minute declared in their ``Minute`` column), and lays the records
    onto the simulated year by position, because a typical year stitches months of different years
    together. The labels carry the station's fixed UTC offset from the file's LOCATION line (Denver:
    UTC−7, no daylight saving), the standard time the run's window is looked up in. The irradiances are
    hourly sums in Wh/m², numerically the hour's mean in W/m²; the pressure is converted from Pa to hPa,
    the unit the raw frame keeps.

    Example: the first record of the Denver TMY3 (1 January, hour 1: −18.0 °C, 85 %, 83 700 Pa, no sun,
    calm) becomes the row labelled 1 January 00:30−07:00 with T −18.0, relative humidity 85.0, Pressure
    837.0 and zero irradiance and wind speed.

    Args:
        filepath: the EPW file.
        year: the simulated year.

    Returns:
        pd.DataFrame: the hourly raw frame with the columns of :data:`RAW_COLUMNS`.

    Raises:
        ValueError: if the file does not hold exactly 8760 records, or their month, day and hour stamps
            are not the hours of a 365-day year in order.
    """
    header = StationHeader.read_epw_header(filepath)
    station_zone = datetime.timezone(datetime.timedelta(hours=float(header["Time Zone"])))
    records = pd.read_csv(filepath, skiprows=EpwRecord.HEADER_LINES, header=None, usecols=list(EpwRecord.COLUMNS.values())).rename(
        columns={position: column for column, position in EpwRecord.COLUMNS.items()}
    )
    if len(records) != EpwRecord.HOURS_PER_YEAR:
        raise ValueError(
            f"The weather file {filepath} (EPW) holds {len(records)} records below its {EpwRecord.HEADER_LINES} "
            f"header lines; a typical meteorological year holds {EpwRecord.HOURS_PER_YEAR}, one per hour."
        )
    stamped_hour = (
        pd.to_datetime({"year": EpwRecord.NON_LEAP_YEAR, "month": records["Month"], "day": records["Day"]}).dt.day_of_year.to_numpy() * 24 + records["Hour"].to_numpy()
    )
    if not np.array_equal(stamped_hour, np.arange(1, EpwRecord.HOURS_PER_YEAR + 1) + 24):
        raise ValueError(
            f"The records of the weather file {filepath} (EPW) are not the hours of a 365-day year in order: "
            "a record's month, day and hour do not match its position in the file."
        )
    data = pd.DataFrame(
        {
            "T": records["T"].astype(float),
            "Pressure": records["Pressure"].astype(float) / EpwRecord.PASCAL_PER_HECTOPASCAL,
            "GHI": records["GHI"].astype(float),
            "DNI": records["DNI"].astype(float),
            "DHI": records["DHI"].astype(float),
            "Wspd": records["Wspd"].astype(float),
            RelativeHumidity.COLUMN: records[RelativeHumidity.COLUMN].astype(float),
        }
    )
    data.index = pd.date_range(f"{year}-01-01 00:30:00", periods=EpwRecord.HOURS_PER_YEAR, freq="h", tz=station_zone)
    return data


def read_nsrdb_data(filepath: str, year: int, *, weather_year: Optional[int] = None) -> pd.DataFrame:
    """Reads a set of hourly NSRDB data, in the place's standard time.

    The rows stand in UTC at the minute of the hour declared in the file's ``Minute`` column (30 for NSRDB
    files, 10 for the PVGIS Seville typical year). The header's line ``Normalzeit`` states the place's
    standard time as hours ahead of UTC, for example ``Normalzeit : UTC+1`` for Madrid.

    Args:
        filepath: the source path without extension; the data is in the ``.dat`` beside it.
        year: the simulated year.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the hourly raw frame, from 1 January 00:<Minute> in the place's standard time.

    Raises:
        ValueError: if the header states no standard time or an impossible one, the ``Minute`` column is missing or not one
            constant integer in 0..59, or the file does not hold the hours of a 365-day year. With a ``weather_year``,
            if the file does not hold that year whole (:meth:`WeatherYearSelection.rows_of`).
    """
    offset_label = "Normalzeit"
    stated_standard_time = StationHeader.read_dat_header(filepath + ".dat").get(offset_label)
    if stated_standard_time is not None:
        stated_standard_time = "0" if stated_standard_time == "UTC" else stated_standard_time.removeprefix("UTC")
    place_offset_in_hours = standard_time_offset_in_hours(
        stated_standard_time, label=offset_label, clock="the place's standard time", filepath=filepath + ".dat"
    )
    # get data
    layout = WeatherSourceFiles.year_layout(WeatherDataSourceEnum.NSRDB)
    selection = WeatherYearSelection(year, weather_year)
    file_path = filepath + ".dat"
    minute_dtype = {layout.constant_minute_column: object} if layout.constant_minute_column is not None else None
    raw_table = pd.read_csv(file_path, sep=",", skiprows=layout.skipped_lines, dtype=minute_dtype)
    sampling_minute = layout.constant_minute_of(raw_table, file_path)
    if layout.constant_minute_column is not None:
        raw_table[layout.constant_minute_column] = sampling_minute
    data = selection.rows_of(raw_table, layout, file_path)
    data = in_standard_time(
        data,
        selection.stamped_year,
        rows_offset_in_hours=0.0,
        place_offset_in_hours=place_offset_in_hours,
        minutes_to_first_label=sampling_minute,
    )
    data = data.rename(
        columns={
            "DHI": "DHI",
            "Temperature": "T",
            "Wind Speed": "Wspd",
            "MM": "Month",
            "DD": "Day",
            "HH": "Hour",
            "Pressure": "Pressure",
            "Wind Direction": "Wdir",
            "GHI": "GHI",
            "DNI": "DNI",
            RelativeHumidity.FILE_COLUMNS[WeatherDataSourceEnum.NSRDB]: RelativeHumidity.COLUMN,
        }
    )
    return selection.on_calendar(data)


def standard_time_offset_in_hours(stated_offset: Optional[str], *, label: str, clock: str, filepath: str) -> float:
    """Return how far a clock named in a weather file's header is ahead of UTC, in hours, outside daylight saving.

    Example: ``"1"`` under the NSRDB label ``Local Time Zone`` of Stockholm is 1.0.

    Args:
        stated_offset: what the header states; ``None`` when it has no such entry.
        label: the entry's name in the header, for the error.
        clock: what the entry describes, for the error: the clock of the file's rows, or the place's standard time.
        filepath: the file, for the error.

    Returns:
        float: the offset in hours, a whole number.

    Raises:
        ValueError: if the header lacks the entry, or it is not a whole number of hours between -14 and 14.
    """
    if stated_offset is None:
        raise ValueError(
            f"The weather file {filepath!r} states no {label!r} in its header. Its rows can only be laid onto the place's own "
            f"day with it: how many hours {clock} is ahead of UTC, 0 for UTC itself."
        )
    try:
        offset_in_hours = float(stated_offset)
    except ValueError:
        offset_in_hours = math.nan
    # float.is_integer() is False for NaN and the infinities too.
    if not offset_in_hours.is_integer() or abs(offset_in_hours) > MAX_TIME_ZONE_OFFSET_IN_HOURS:
        raise ValueError(
            f"The weather file {filepath!r} states {label} {stated_offset!r}, which is not a whole number of hours from UTC "
            f"between -{MAX_TIME_ZONE_OFFSET_IN_HOURS:g} and {MAX_TIME_ZONE_OFFSET_IN_HOURS:g}."
        )
    return offset_in_hours


def in_standard_time(
    rows: pd.DataFrame, year: int, *, rows_offset_in_hours: float, place_offset_in_hours: float, minutes_to_first_label: int = 0
) -> pd.DataFrame:
    """Lay a year of evenly spaced rows onto a year in the place's standard time.

    The household of a run lives by the clock of its place, without daylight saving, and timestep 0 is its midnight of
    1 January. The weather has to stand in the same clock, or the sun rises at the wrong hour of the household's day. The
    labels carry their offset from UTC, so the sun position calculated for them is that of the right instant.

    A row keeps its instant. Rows that stand in UTC begin at 01:00 for a place at UTC+1; the hour before belongs to the
    year before, which the file does not hold, and gets the values of the hour after it. The file's last hour falls into the
    next year and is dropped. At a place behind the rows' clock the last hour is repeated and the first one dropped. If
    several hours are missing, each gets the values of the nearest one.

    Example: with rows in UTC for a place at UTC+1, the row of 21 June 11:30 UTC is labelled 21 June 12:30+01:00. The hours
    from 00:00 and from 01:00 on 1 January both hold the file's first hour.

    Args:
        rows: the rows in the file's order, a whole number of them per hour, from 1 January on. Their index is not read.
        year: the year to label the rows with: the simulated year, or the weather year if the run states one.
        rows_offset_in_hours: how far the clock the rows stand in is ahead of UTC.
        place_offset_in_hours: how far the place's standard time is ahead of UTC.
        minutes_to_first_label: where the first row stands, in minutes after midnight (0..59): for example 30 for hourly
            means labelled at the middle of their hour, or 10 for files sampled at hh:10.

    Returns:
        pd.DataFrame: as many rows, moved by the difference of the two clocks and labelled in the place's standard time.

    Raises:
        ValueError: if the rows are not a whole year, or if ``minutes_to_first_label`` is not an integer in 0..59.
    """
    if isinstance(minutes_to_first_label, bool) or not isinstance(minutes_to_first_label, int) or not 0 <= minutes_to_first_label < 60:
        raise ValueError(f"minutes_to_first_label must be an integer in 0..59, got {minutes_to_first_label!r}.")
    rows_per_hour = next((len(rows) // hours for hours in (365 * 24, 366 * 24) if len(rows) and len(rows) % hours == 0), None)
    if rows_per_hour is None:
        raise ValueError(f"The {len(rows)} rows of the weather file are not a year of 365 or 366 days with the same number of rows in every hour.")
    source_rows = np.arange(len(rows)) - int((place_offset_in_hours - rows_offset_in_hours) * rows_per_hour)
    source_hours = np.clip(source_rows // rows_per_hour, 0, len(rows) // rows_per_hour - 1)
    moved = rows.iloc[source_hours * rows_per_hour + source_rows % rows_per_hour].copy()
    moved.index = pd.date_range(
        pd.Timestamp(f"{year}-01-01", tz=datetime.timezone(datetime.timedelta(hours=place_offset_in_hours)))
        + pd.Timedelta(minutes=minutes_to_first_label),
        periods=len(rows),
        freq=pd.Timedelta(hours=1) / rows_per_hour,
    )
    return moved


def read_nsrdb_15min_data(filepath: str, year: int, *, weather_year: Optional[int] = None) -> pd.DataFrame:
    """Reads a set of NSRDB data in 15 min resolution, in the place's standard time.

    The header states two offsets from UTC: ``Time Zone`` is the clock the rows stand in, ``Local Time Zone`` the
    place's standard time. The two agree in the file of Stockholm; the rows of every other shipped file
    stand in UTC. :func:`in_standard_time` turns the rows from the one to the other.

    Args:
        filepath: the data file.
        year: the simulated year.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the quarter-hourly raw frame, from 1 January 00:00 in the place's standard time.

    Raises:
        ValueError: if the header lacks one of the offsets or states an impossible one, or the file is not a 365-day
            quarter-hourly year. With a ``weather_year``, if the file does not hold that year whole
            (:meth:`WeatherYearSelection.rows_of`).
    """
    header = StationHeader.read_csv_header(filepath)
    rows_offset_in_hours, place_offset_in_hours = (
        standard_time_offset_in_hours(header.get(label), label=label, clock=clock, filepath=filepath)
        for label, clock in (("Time Zone", "the clock of its rows"), ("Local Time Zone", "the place's standard time"))
    )
    layout = WeatherSourceFiles.year_layout(WeatherDataSourceEnum.NSRDB_15MIN)
    selection = WeatherYearSelection(year, weather_year)
    data = selection.rows_of(pd.read_csv(filepath, encoding="utf-8", skiprows=layout.skipped_lines), layout, filepath)
    data = in_standard_time(
        data, selection.stamped_year, rows_offset_in_hours=rows_offset_in_hours, place_offset_in_hours=place_offset_in_hours
    )
    data = data.rename(
        columns={
            "Temperature": "T",
            "Wind Speed": "Wspd",
            RelativeHumidity.FILE_COLUMNS[WeatherDataSourceEnum.NSRDB_15MIN]: RelativeHumidity.COLUMN,
        }
    )
    return selection.on_calendar(data)


def _read_dwd_subhourly_data(filepath: str, year: int, *, data_source: WeatherDataSourceEnum, weather_year: Optional[int]) -> pd.DataFrame:
    """Read a DWD export finer than an hour, whose rows stand in UTC, as a frame in German standard time.

    The direct normal irradiance is derived from the sun of the year the rows are labelled with: ``weather_year``, or
    ``year`` without one.

    Args:
        filepath: the data file, whose second row carries the station coordinates.
        year: the simulated year.
        data_source: ``DWD_10MIN`` or ``DWD_15MIN``; decides the resolution and the name of the humidity column.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the raw frame at the file's resolution.

    Raises:
        ValueError: if the file does not hold one year of 365 or 366 days at its resolution. With a ``weather_year``, if it
            does not hold that year whole (:meth:`WeatherYearSelection.rows_of`).
    """
    # get location
    longitude_in_degrees, latitude_in_degrees = read_station_coordinates(filepath)

    # get data
    layout = WeatherSourceFiles.year_layout(data_source)
    selection = WeatherYearSelection(year, weather_year)
    data = selection.rows_of(pd.read_csv(filepath, encoding="utf-8", skiprows=layout.skipped_lines), layout, filepath)
    data.index = pd.date_range(
        f"{selection.stamped_year}-01-01 00:00:00", periods=len(data), freq=pd.Timedelta(hours=1) / layout.rows_per_hour, tz="UTC"
    )
    data = data.rename(
        columns={
            "diffuse_irradiance": "DHI",
            "temperature": "T",
            "wind_speed": "Wspd",
            "month": "Month",
            "day": "Day",
            "hour": "Hour",
            "minute": "Minutes",
            "pressure": "Pressure",
            "wind_direction": "Wdir",
            "global_irradiance": "GHI",
            RelativeHumidity.FILE_COLUMNS[data_source]: RelativeHumidity.COLUMN,
        }
    )
    # calculate direct normal
    data["direct_horizontal_irradiance"] = data["GHI"] - data["DHI"]
    data["DNI"] = calculate_direct_normal_irradiance_in_watt_per_square_meter(
        data["direct_horizontal_irradiance"], longitude_in_degrees, latitude_in_degrees
    )
    return selection.on_calendar(
        in_standard_time(data, selection.stamped_year, rows_offset_in_hours=0.0, place_offset_in_hours=GERMAN_STANDARD_TIME_OFFSET_IN_HOURS)
    )


def read_dwd_10min_data(filepath: str, year: int, *, weather_year: Optional[int] = None) -> pd.DataFrame:
    """Reads a set of DWD data in 10 min resolution. Its rows stand in UTC; the frame stands in German standard time.

    https://github.com/earthobservations/wetterdienst/tree/main

    Args:
        filepath: the data file, whose second row carries the station coordinates.
        year: the simulated year.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the ten-minutely raw frame.

    Raises:
        ValueError: if the file does not hold one year of 365 or 366 days at its resolution. With a ``weather_year``, if it
            does not hold that year whole (:meth:`WeatherYearSelection.rows_of`).
    """
    return _read_dwd_subhourly_data(filepath, year, data_source=WeatherDataSourceEnum.DWD_10MIN, weather_year=weather_year)


def read_dwd_15min_data(filepath: str, year: int, *, weather_year: Optional[int] = None) -> pd.DataFrame:
    """Reads a set of DWD data in 15 min resolution. Its rows stand in UTC; the frame stands in German standard time.

    https://github.com/earthobservations/wetterdienst/tree/main

    The index has one quarter hour per row of the file, whatever the run's span is, from 1 January 00:00
    of the simulated year: the rows are laid onto the year by position. With a ``weather_year`` the index
    covers exactly the simulated year, and every row stands on the month, day and time the file states for
    it in UTC, turned into German standard time.

    Args:
        filepath: the data file, whose second row carries the station coordinates.
        year: the simulated year.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the quarter-hourly raw frame.

    Raises:
        ValueError: if the file does not hold one year of 365 or 366 days at its resolution. With a ``weather_year``, if it
            does not hold that year whole (:meth:`WeatherYearSelection.rows_of`).
    """
    return _read_dwd_subhourly_data(filepath, year, data_source=WeatherDataSourceEnum.DWD_15MIN, weather_year=weather_year)


def read_era5_data(filepath: str, year: int, *, data_source: WeatherDataSourceEnum, weather_year: Optional[int] = None) -> pd.DataFrame:
    """Read an hourly export in the time convention of the ERA5 reanalysis as a half-hourly raw frame in local standard time.

    https://cds.climate.copernicus.eu/cdsapp#!/dataset/reanalysis-era5-single-levels?tab=overview

    Open-Meteo delivers its historical weather in the same convention, so its files (``OPEN_METEO``) are read here too.
    ERA5 stamps its rows in UTC, whatever the place, and gives the two kinds of columns a different meaning:

    - Temperature, humidity, pressure and wind are the values **at** the stamp.
    - The irradiances are the means of the hour that **ends** at the stamp.

    The frame therefore has a row at every full and half hour. The first kind stands at the full hour; an irradiance
    stands at the middle of its hour, where the sun is that produced it. The rows between are interpolated linearly.
    Example: the global irradiance of the row stamped 12:00 is the mean from 11:00 to 12:00 and stands at 11:30.

    The hour from 23:00 on 31 December is stamped in the next year, which the file does not hold. The row of
    1 January 00:00 takes its place: it is the same hour a year earlier.

    The finished rows are laid onto the place's own day by :func:`in_standard_time`.

    Args:
        filepath: the data file. Its first row names the columns ``location``, ``longitude``, ``latitude`` and
            ``utc_offset_in_hours``, the hours the place's standard time is ahead of UTC. The second row holds their values,
            and the hourly rows, stamped in UTC, follow below a column header of their own.
        year: the simulated year.
        data_source: ``ERA5`` or ``OPEN_METEO``; decides which columns state the date and the humidity.
        weather_year: the year to take from the file and lay onto ``year`` by date, or ``None`` to lay the rows by position.

    Returns:
        pd.DataFrame: the raw frame with the columns of :data:`RAW_COLUMNS`, from 1 January 00:00 to 31 December 23:30 in the
        place's standard time.

    Raises:
        ValueError: if the header states no offset or an impossible one, a column is missing or has a gap, which the
            interpolation would fill unnoticed, or the rows are not the full hours of a 365-day year in order, from
            1 January 00:00. With a ``weather_year``, if the file does not hold that year whole
            (:meth:`WeatherYearSelection.rows_of`).
    """
    offset_label = "utc_offset_in_hours"
    place_offset_in_hours = standard_time_offset_in_hours(
        StationHeader.read_csv_header(filepath).get(offset_label), label=offset_label, clock="the place's standard time", filepath=filepath
    )
    longitude_in_degrees, latitude_in_degrees = read_station_coordinates(filepath)
    selection = WeatherYearSelection(year, weather_year)
    layout = WeatherSourceFiles.year_layout(data_source)
    data = selection.rows_of(pd.read_csv(filepath, encoding="utf-8", skiprows=layout.skipped_lines), layout, filepath)
    humidity_column = RelativeHumidity.FILE_COLUMNS[data_source]
    for column in ("temperature", "wind_speed", "pressure", humidity_column, "global_irradiance", "direct_irradiance"):
        if column not in data:
            raise ValueError(f"The weather file {filepath!r} has no column {column!r}.")
        if data[column].isna().any():
            first_gap = int(data[column].isna().to_numpy().argmax())
            raise ValueError(f"The weather file {filepath!r} has no value for {column!r} in its hour {first_gap} of the year, counted from 0.")
    if weather_year is None:
        layout.check_dates(data, EpwRecord.NON_LEAP_YEAR, filepath)

    half_hours = pd.date_range(f"{selection.stamped_year}-01-01 00:00:00", periods=2 * len(data), freq="30min", tz="UTC")
    full_hours, mid_hours = half_hours[::2], half_hours[1::2]
    at_the_stamp = data[["temperature", "wind_speed", "pressure", humidity_column]]
    at_the_stamp = at_the_stamp.set_axis(["T", "Wspd", "Pressure", RelativeHumidity.COLUMN], axis="columns").set_axis(full_hours)

    # The row stamped 01:00 holds the hour from 00:00, whose middle is the first of mid_hours, and so on.
    irradiances = data[["global_irradiance", "direct_irradiance"]].astype(float).iloc[np.roll(np.arange(len(data)), -1)]
    irradiances = irradiances.set_axis(["GHI", "direct_horizontal"], axis="columns").set_axis(mid_hours)
    irradiances["DHI"] = irradiances["GHI"] - irradiances["direct_horizontal"]
    irradiances["DNI"] = calculate_direct_normal_irradiance_in_watt_per_square_meter(
        irradiances["direct_horizontal"], longitude_in_degrees, latitude_in_degrees
    )
    samples = pd.concat([at_the_stamp, irradiances[["GHI", "DHI", "DNI"]]], axis="columns", sort=True).reindex(half_hours)
    # Linear interpolation fills the gaps between two samples; the year's first and last half hour take the nearest one.
    interpolated = samples.interpolate(method="linear", limit_direction="both")
    interpolated = in_standard_time(
        interpolated, selection.stamped_year, rows_offset_in_hours=0.0, place_offset_in_hours=place_offset_in_hours
    )
    return selection.interpolated_on_calendar(interpolated, samples)


def calculate_direct_normal_irradiance_in_watt_per_square_meter(
    direct_horizontal_irradiance_in_watt_per_square_meter: pd.Series,
    lon_in_degrees: float,
    lat_in_degrees: float,
    zenith_tol_in_degrees: float = 87.0,
) -> pd.Series:
    """Calculates the direct NORMAL irradiance in W/m² from the direct horizontal irradiance in W/m² using PV lib.

    Based on the tsib project @[tsib-kotzur] (Check header)

    Parameters
    ----------
    direct_horizontal_irradiance_in_watt_per_square_meter: pd.Series with time index
        Direct horizontal irradiance in W/m²
    lon_in_degrees: float
        Longitude of the location in degrees
    lat_in_degrees: float
        Latitude of the location in degrees
    zenith_tol_in_degrees: float, optional
        The zenith angle in degrees at which the sun's position is clamped before dividing by its cosine,
        so that the divisor cannot approach zero toward the horizon or go negative past it. Must lie
        strictly between 0 and 90.

    Returns:
        Direct normal irradiance in W/m²

    Raises:
        ValueError: If ``zenith_tol_in_degrees`` is not strictly between 0 and 90, or if the result contains NaN, which
            means the horizontal irradiance or the solar position was NaN at some timestep.
    """
    if not 0 < zenith_tol_in_degrees < 90:
        raise ValueError(
            "zenith_tol_in_degrees must lie strictly between 0 and 90 degrees so that its cosine is "
            f"positive, got {zenith_tol_in_degrees}."
        )
    solar_pos = pvlib.solarposition.get_solarposition(
        direct_horizontal_irradiance_in_watt_per_square_meter.index, lat_in_degrees, lon_in_degrees
    )
    # Clamp the zenith angle at zenith_tol_in_degrees before dividing by its cosine. This must be a single
    # .loc assignment: the earlier chained form (solar_pos["apparent_zenith"][mask] = tol) wrote into a
    # temporary under pandas copy-on-write and had no effect, so DNI was unbounded near the horizon
    # and negative past it (pandas reported this as ChainedAssignmentError).
    solar_pos.loc[solar_pos["apparent_zenith"] > zenith_tol_in_degrees, "apparent_zenith"] = zenith_tol_in_degrees
    dni_in_watt_per_square_meter = direct_horizontal_irradiance_in_watt_per_square_meter.div(
        solar_pos["apparent_zenith"].apply(math.radians).apply(math.cos)
    )
    if dni_in_watt_per_square_meter.isnull().any():
        nan_irradiance = int(direct_horizontal_irradiance_in_watt_per_square_meter.isnull().sum())
        nan_zenith = int(solar_pos["apparent_zenith"].isnull().sum())
        nan_mask = dni_in_watt_per_square_meter.isnull()
        raise ValueError(
            f"The direct normal irradiance is NaN at {int(nan_mask.sum())} of "
            f"{len(dni_in_watt_per_square_meter)} timesteps, the first at "
            f"{dni_in_watt_per_square_meter.index[nan_mask][0]}. The direct horizontal irradiance is NaN "
            f"at {nan_irradiance} timesteps and the solar zenith angle at {nan_zenith} "
            f"(lat={lat_in_degrees}, lon={lon_in_degrees}). A NaN irradiance points at a gap in the "
            "weather file; a NaN zenith at the time index or the coordinates."
        )
    return dni_in_watt_per_square_meter

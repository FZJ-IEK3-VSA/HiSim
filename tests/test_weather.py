"""Tests for the Weather component and WeatherConfig.

Covers a full-year DNI sanity check on the component, the two named constructors of the
configuration -- the catalogue station and the data file, which have to agree about a station
reached both ways -- and the one schema the component reads a produced frame under.
"""
import dataclasses
import importlib
import math
import pathlib
import pickle
from typing import Any, Dict

import numpy as np
import pandas as pd
import pvlib
import pytest

from hisim import component
from hisim.components import weather
from hisim.components.weather import calculation
from hisim.components.weather.preparation import WeatherYearSeries
from hisim.config import DisplayConfig
from hisim.energy_system import expand_groups
from hisim.energy_system.configure import configure_energy_system
from hisim.energy_system.document import RawDocument
from hisim.energy_system.loader import EnergySystemReader
from hisim.preparation.phase import PreparationError
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


@pytest.mark.base
def test_weather() -> None:
    """Verify Weather component produces total annual DNI above sanity threshold over full-year simulation."""
    mysim: SimulationParameters = SimulationParameters.full_year(
        year=2021, seconds_per_timestep=60
    )
    my_weather_config: weather.WeatherConfig = weather.WeatherConfig.preset_aachen("Weather")
    my_weather: weather.Weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=mysim
    )

    number_of_outputs: int = fft.get_number_of_outputs([my_weather])
    stsv: component.SingleTimeStepValues = component.SingleTimeStepValues(
        number_of_outputs
    )

    # Add Global Index to component outputs.
    fft.add_global_index_of_components([my_weather])
    fft.prepare_alone(my_weather)
    # Simulate.  The global_index is constant for the whole simulation, so
    # hoist the attribute lookup out of the 525 600-iteration loop.  A running
    # accumulator adds the per-timestep DNI values in the same left-to-right
    # order as sum(dni) would, so the result is bit-identical while avoiding a
    # ~525 K-element list allocation and a second O(n) reduction pass.
    idx: int = my_weather.dni_output.global_index
    total_dni: float = 0.0
    for i in range(60 * 24 * 365):
        my_weather.i_simulate(i, stsv, False)
        total_dni += stsv.values[idx]

    # Each per-timestep DNI value is an irradiance in W/m^2. Summing it
    # across timesteps gives W/m^2*timesteps; multiply by the timestep
    # length (seconds) to get W*s/m^2, then convert W*s to kWh so the
    # compared quantity is an annual energy density in kWh/m^2/year.
    seconds_per_hour: int = 3600
    watt_second_to_kwh: float = 1 / (1000 * seconds_per_hour)  # W*s -> kWh
    annual_dni_kwh_per_m2: float = (
        total_dni * mysim.seconds_per_timestep * watt_second_to_kwh
    )
    assert annual_dni_kwh_per_m2 > 950  # kWh/m^2/year


def _build_weather_with_cache(
    tmp_path: pathlib.Path,
    omitted_column: str = "",
) -> weather.Weather:
    """Build a Weather component whose cache file has already been written.

    Writes a small cache CSV into *tmp_path* so that
    ``i_prepare_simulation`` takes the cached-file branch instead of
    re-processing the raw weather data.  The frame carries every column the
    producer produces, except *omitted_column* when one is named.

    The entry goes in through the cache entry's own ``writing`` rather than
    straight to the path, because a lookup only counts an entry as present when
    the companion metadata beside it hashes to the name it is filed under.
    Writing the CSV alone would leave an entry nothing describes, which the
    lookup deletes on sight, and the cached branch this fixture exists to reach
    would never be taken.  The entry is filed under the producer key the
    component itself derives, so the fixture cannot drift away from the key the
    component looks up.
    """
    mysim = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    mysim.cache_dir_path = str(tmp_path)
    my_config: weather.WeatherConfig = weather.WeatherConfig.preset_aachen("Weather")
    my_weather: weather.Weather = weather.Weather(
        config=my_config, my_simulation_parameters=mysim
    )

    entry = fft.weather_cache_entry(my_config, mysim)
    columns = [column for column in calculation.PRODUCED_COLUMNS if column != omitted_column]
    data = {col: [float(i) * 10 for i in range(24)] for col in columns}
    labels = pd.date_range("2021-01-01 00:00", periods=24, freq="h", name=calculation.ProducedFrame.INDEX_NAME)
    with entry.writing() as temporary_cache_filepath:
        pd.DataFrame(data, index=labels).to_csv(temporary_cache_filepath)
    return my_weather


@pytest.mark.base
def test_the_package_answers_to_every_name_it_publishes_and_to_no_other() -> None:
    """The lazy facade resolves each public name, from the module it says, and refuses the rest.

    The package imports none of its submodules at import time (PEP 562), so that importing the
    producer does not drag the component and the post-processing in with it. The names still have to
    resolve -- ``from hisim.components.weather import Weather``, ``importlib.import_module`` plus
    ``getattr`` on a recorded class path, ``describe``, pickling -- and a name that is not published
    has to fail like a missing module attribute rather than silently.
    """
    published = getattr(weather, "_MODULE_PER_NAME")  # noqa: B009  # inspect package export map without W0212
    assert sorted(weather.__all__) == sorted(published)
    for name, module_name in published.items():
        resolved = getattr(weather, name)
        assert resolved is getattr(importlib.import_module(module_name), name), name

    with pytest.raises(AttributeError, match="produce_weather_series"):
        _ = weather.produce_weather_series


@pytest.mark.base
def test_the_component_class_carries_the_package_as_its_public_name() -> None:
    """``Weather.__module__`` is the package, however the class was reached.

    33 recorded twins and the generated JSON schema spell the weather
    ``hisim.components.weather.Weather``, and both ``get_full_classname`` and the recorder read
    ``__module__`` to say so. The pin sits beside the class rather than in the lazy facade, because a
    direct import of the submodule does not run the facade.
    """
    from hisim.components.weather.weather import Weather as DirectlyImported  # pylint: disable=import-outside-toplevel

    assert DirectlyImported.__module__ == "hisim.components.weather"
    assert DirectlyImported.get_full_classname() == "hisim.components.weather.Weather"
    assert pickle.loads(pickle.dumps(DirectlyImported)) is DirectlyImported


@pytest.mark.base
def test_the_series_read_exactly_the_columns_the_producer_writes() -> None:
    """The frame has one schema, and both ends of it are the same list.

    ``WeatherYearSeries.COLUMN_PER_SERIES`` is what the preparation step reads; ``PRODUCED_COLUMNS`` is what the
    producer writes. A column in one and not the other is either a series nothing reads or a read that
    fails mid-run, and both used to be possible because the reader spelled its columns out one literal
    at a time.
    """
    columns = list(WeatherYearSeries.COLUMN_PER_SERIES.values())
    assert sorted(columns) == sorted(calculation.PRODUCED_COLUMNS)
    fields = [field.name for field in dataclasses.fields(WeatherYearSeries)]
    assert sorted(fields) == sorted(["source", "standard_time_labels", *WeatherYearSeries.COLUMN_PER_SERIES])


@pytest.mark.base
def test_weather_cache_missing_column_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    """A cached frame that lacks a produced column stops the run and says which file to look at.

    An entry filed under the producer's key was written by that producer and carries every column it
    writes, so a frame without one was not written by it. Reading it anyway -- the pressure used to be
    filled in with zeros and a warning -- puts a fabricated series into a run whose results are then
    reported as if they had been computed.
    """
    my_weather = _build_weather_with_cache(tmp_path, omitted_column="Pressure")

    with pytest.raises(PreparationError, match="KeyError.*Pressure") as refusal:
        fft.prepare_components(my_weather)
    assert isinstance(refusal.value.__cause__, KeyError)
    assert str(tmp_path) in str(refusal.value)


@pytest.mark.base
def test_weather_cache_pressure_present_read_from_cache(
    tmp_path: pathlib.Path,
) -> None:
    """A cached weather file with a 'Pressure' column reads the cached values."""
    my_weather = _build_weather_with_cache(tmp_path)
    fft.prepare_components(my_weather)
    my_weather.i_prepare_simulation()
    assert list(my_weather.year_series.pressure_in_hectopascal) == pytest.approx([float(i) * 10 for i in range(24)])
    assert my_weather.window_offset_in_timesteps == 0


@pytest.mark.base
def test_weather_default_display_config_is_not_shared() -> None:
    """Two Weather instances using the default display config get distinct instances.

    Regression test for the mutable default argument ``DisplayConfig()`` in
    ``Weather.__init__``: each call relying on the default must construct a
    fresh ``DisplayConfig`` rather than sharing a single definition-time
    instance (see KB-3284 for the identity-isolation testing approach).
    """
    mysim: SimulationParameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=3600
    )
    my_config: weather.WeatherConfig = weather.WeatherConfig.preset_aachen("Weather")
    first: weather.Weather = weather.Weather(
        config=my_config, my_simulation_parameters=mysim
    )
    second: weather.Weather = weather.Weather(
        config=my_config, my_simulation_parameters=mysim
    )

    assert isinstance(first.my_display_config, DisplayConfig)
    assert isinstance(second.my_display_config, DisplayConfig)
    # Identity check: must not be the same shared instance.
    assert first.my_display_config is not second.my_display_config

    # Mutation must not propagate across instances.
    first.my_display_config.pretty_name = "first"
    assert second.my_display_config.pretty_name is None


@pytest.mark.base
def test_the_zenith_clamp_bounds_the_direct_normal_irradiance_near_the_horizon() -> None:
    """With the clamp applied, DNI is never negative and never exceeds ``dhi / cos(zenith_tol)``.

    DNI is the horizontal irradiance divided by the cosine of the zenith angle; the clamp caps the angle
    at ``zenith_tol_in_degrees`` so the divisor cannot approach zero or go negative. A constant non-zero
    horizontal irradiance over a full day makes a missing clamp obvious: the night timesteps come out
    negative.
    """
    index = pd.date_range("2021-06-21", periods=24 * 12, freq="5min", tz="UTC")
    horizontal = pd.Series(50.0, index=index)
    zenith_tol = 87.0

    dni = weather.calculate_direct_normal_irradiance_in_watt_per_square_meter(
        horizontal, lon_in_degrees=6.08, lat_in_degrees=50.78, zenith_tol_in_degrees=zenith_tol
    )

    bound = 50.0 / math.cos(math.radians(zenith_tol))
    zenith = pvlib.solarposition.get_solarposition(index, 50.78, 6.08)["apparent_zenith"]
    assert (zenith > zenith_tol).any(), "the day must contain low-sun timesteps for the clamp to matter"
    assert (dni >= 0).all(), "past the horizon the divisor went negative, so the clamp did not apply"
    assert dni.max() <= bound + 1e-9, f"DNI {dni.max():.1f} exceeds the clamped bound {bound:.1f}"
    assert dni[zenith > zenith_tol].round(6).nunique() == 1, "every clamped timestep must divide by the same cosine"
    highest_sun = zenith.idxmin()
    expected_at_noon = 50.0 / math.cos(math.radians(zenith[highest_sun]))
    assert dni[highest_sun] == pytest.approx(expected_at_noon), "an unclamped timestep must divide by its own cosine"


@pytest.mark.base
def test_a_zenith_clamp_outside_the_open_interval_is_refused() -> None:
    """A clamp angle at or past 90 degrees would make the divisor zero or negative; the function refuses it.

    Catches: a caller passing a clamp that defeats the clamp, which would come out as huge or negative
    irradiance instead of an error.
    """
    index = pd.date_range("2021-06-21", periods=3, freq="h", tz="UTC")
    horizontal = pd.Series(50.0, index=index)
    for bad in (90.0, 100.0, 0.0, -20.0):
        with pytest.raises(ValueError, match="strictly between 0 and 90"):
            weather.calculate_direct_normal_irradiance_in_watt_per_square_meter(
                horizontal, lon_in_degrees=6.08, lat_in_degrees=50.78, zenith_tol_in_degrees=bad
            )


@pytest.mark.base
def test_a_nan_in_the_horizontal_irradiance_is_reported_with_its_timestep() -> None:
    """A gap in the weather data names the timestep and the side that was NaN, instead of a bare failure.

    Catches: the error going back to a message that says nothing about where or why.
    """
    index = pd.date_range("2021-06-21 10:00", periods=4, freq="h", tz="UTC")
    horizontal = pd.Series([50.0, float("nan"), 50.0, 50.0], index=index)
    with pytest.raises(ValueError) as caught:
        weather.calculate_direct_normal_irradiance_in_watt_per_square_meter(
            horizontal, lon_in_degrees=6.08, lat_in_degrees=50.78
        )
    message = str(caught.value)
    assert "1 of 4 timesteps" in message
    assert "2021-06-21 11:00" in message
    assert "horizontal irradiance is NaN at 1" in message


#: The shipped Aachen test reference year, named as a file rather than as a catalogue station.
#: ``${inputs}`` is the portable spelling every path in an energy-system file uses -- an absolute
#: one is refused by the structural validator wherever it appears, constructor arguments included.
WEATHER_FROM_FILE_ENTRY = """  Weather:
    class: hisim.components.weather.Weather
    constructor:
      for_data_file:
        path: ${inputs}/weather/test-reference-years_1995-2012_1-location/data_processed/aachen_center.dat
        data_source: DWD_TRY
        heating_reference_temperature_in_celsius: -7.0
"""


def _origins_of(entries: str) -> Dict[str, Any]:
    """Configures one inline energy-system file and returns each entry's built configuration.

    The origins rather than the finished configurations, because an origin is exactly what the
    builder produced, before any override or sized field enters into it -- which is the thing a
    Python call to the same constructor has to match.

    Args:
        entries: The body of the ``components`` block, indented by two spaces.

    Returns:
        Dict[str, Any]: a mapping from component name to the configuration its builder produced.
    """
    text = f"schema_version: 6\nname: weather constructors\nsetup_kind: demo\ncomponents:\n{entries}"
    model = EnergySystemReader.build(RawDocument.parse_text(text, "inline"), "inline")
    expanded, _ = expand_groups(model)
    return dict(configure_energy_system(expanded).origins)


def _shipped_aachen_file() -> str:
    """The ``.dat`` of the catalogue's Aachen station, as it lies in this checkout.

    Returns:
        str: the absolute path of the file ``LocationEnum.AACHEN`` names the stem of.
    """
    return (
        weather.WeatherConfig.for_location(
            "Weather", weather.LocationEnum.AACHEN, -7.0
        ).source_path
        + ".dat"
    )


@pytest.mark.base
def test_the_same_weather_reached_by_file_and_by_catalogue_differs_only_in_its_label() -> None:
    """Pointing the file constructor at a shipped station rebuilds that station's configuration.

    The catalogue entry is a path plus a reader, so naming that path and that reader has to give
    the same configuration -- otherwise the two constructors disagree about what a weather *is*
    and a data set would read differently depending on which door it came through.

    The one field that does differ is ``location``, and it differs because it has to: the
    catalogue knows the station is called ``Aachen``, while a bare file knows only its own name.
    """
    catalogue = weather.WeatherConfig.for_location(
        "Weather", weather.LocationEnum.AACHEN, -7.0
    )
    from_file = weather.WeatherConfig.for_data_file(
        "Weather",
        _shipped_aachen_file(),
        weather.WeatherDataSourceEnum.DWD_TRY,
        -7.0,
    )

    differing = {
        field.name
        for field in dataclasses.fields(weather.WeatherConfig)
        if getattr(catalogue, field.name) != getattr(from_file, field.name)
    }
    assert differing == {"location"}
    assert catalogue.location == "Aachen"
    assert from_file.location == "aachen_center"


@pytest.mark.base
@pytest.mark.parametrize("extension", [".dat", ".DAT", ".csv", ".CSV"])
def test_a_reader_that_appends_an_extension_is_given_the_stem(
    tmp_path: pathlib.Path, extension: str
) -> None:
    """The extension the DWD reader appends itself is taken off the path the author wrote.

    ``read_dwd_try_data`` opens ``<source_path>.dat``, so a configuration storing the path with
    its extension would have the component look for ``aachen_center.dat.dat``. The author still
    names a file that exists -- anything else is a typo they want to hear about -- so the
    stripping happens here rather than being pushed onto them.
    """
    weather_file = tmp_path / f"station{extension}"
    weather_file.write_text("dummy weather data", encoding="utf-8")

    config = weather.WeatherConfig.for_data_file(
        "Weather", str(weather_file), weather.WeatherDataSourceEnum.DWD_TRY, -7.0
    )

    assert config.source_path == str(tmp_path / "station")
    assert config.location == "station"


@pytest.mark.base
def test_a_reader_that_opens_the_path_itself_keeps_the_extension() -> None:
    """A sub-hourly source names its file, not a stem, so nothing may be taken off it.

    ``WeatherSourceFiles.SUFFIXES`` is what says which of the two a source is: ``DWD_TRY`` and
    ``NSRDB`` append something to the stored path and the rest open it as it stands. Stripping a
    ``.csv`` from an ``NSRDB_15MIN`` path leaves a name no file on disk has.
    """
    shipped = weather.WeatherConfig.for_location(
        "Weather", weather.LocationEnum.FR, -7.0
    ).source_path

    config = weather.WeatherConfig.for_data_file(
        "Weather", shipped, weather.WeatherDataSourceEnum.NSRDB_15MIN, -7.0
    )

    assert shipped.endswith(".csv")
    assert config.source_path == shipped
    assert calculation.WeatherSourceFiles.SUFFIXES[weather.WeatherDataSourceEnum.NSRDB_15MIN] == ("",)


@pytest.mark.base
def test_a_weather_file_that_is_not_there_is_refused_naming_the_path(
    tmp_path: pathlib.Path,
) -> None:
    """A missing file is a configuration error, reported with the path that was written.

    Deferred to the reader it would surface at the first timestep, after the occupancy profiles
    and the building have been built, as a ``FileNotFoundError`` over a path the configuration had
    already stripped an extension off.
    """
    missing = tmp_path / "no_such_station.dat"

    with pytest.raises(ValueError, match=str(missing)):
        weather.WeatherConfig.for_data_file(
            "Weather", str(missing), weather.WeatherDataSourceEnum.DWD_TRY, -7.0
        )


@pytest.mark.base
def test_a_weather_named_as_a_file_in_an_energy_system_file_builds_the_same_configuration() -> None:
    """Catches the file constructor being callable from Python but not from a file.

    A constructor is part of the file format, so the executor has to decode its arguments -- the
    reader by enum member name -- and expand the ``${inputs}`` reference of its path *before* the
    call, since the builder consumes the path and checks that it is there. Without that expansion
    the entry fails on a path literally spelt ``${inputs}/...``.
    """
    origins = _origins_of(WEATHER_FROM_FILE_ENTRY)

    assert origins["Weather"] == weather.WeatherConfig.for_data_file(
        "Weather",
        _shipped_aachen_file(),
        weather.WeatherDataSourceEnum.DWD_TRY,
        -7.0,
    )
    # Hand-derived, so that the constructor is not the only oracle here: the file's own stem as
    # the label, and the stem of the pair as the stored path.
    assert origins["Weather"].location == "aachen_center"
    assert origins["Weather"].source_path.endswith("aachen_center")


@pytest.mark.base
@pytest.mark.parametrize(
    "weather_file",
    sorted(
        (
            pathlib.Path(__file__).resolve().parent.parent
            / "hisim"
            / "inputs"
            / "weather"
            / "NSRDB_15min"
        ).glob("*/*.csv")
    ),
    ids=lambda path: path.parent.name,
)
def test_every_shipped_nsrdb_15min_file_closes_its_irradiance_balance(weather_file: pathlib.Path) -> None:
    """Direct normal x cos(zenith) + diffuse equals global horizontal at HiSim's timestamps.

    The NSRDB 15-minute headers state whether their rows are UTC or UTC+1 in ``Time Zone``. Reading the
    rows as UTC when the header states UTC+1 puts the sun an hour late, so the closure fails by tens of
    W/m2 on a clear day. The tolerance covers the files' integer irradiance rounding on every row.
    """
    station = calculation.get_coordinates(
        str(weather_file), weather.WeatherDataSourceEnum.NSRDB_15MIN
    )
    raw = calculation.read_nsrdb_15min_data(str(weather_file), 2019)
    zenith = pvlib.solarposition.get_solarposition(
        raw.index, float(station["latitude"]), float(station["longitude"])
    )["apparent_zenith"]
    direct_horizontal = raw["DNI"].to_numpy() * np.cos(np.radians(zenith.to_numpy()))
    reconstructed = direct_horizontal + raw["DHI"].to_numpy()
    mismatch = np.abs(reconstructed - raw["GHI"].to_numpy())
    tolerance_in_watt_per_square_meter = 2.0
    worst = int(mismatch.argmax())
    assert float(mismatch[worst]) < tolerance_in_watt_per_square_meter, (
        f"{weather_file.parent.name}: direct normal x cos(zenith) + diffuse differs from global horizontal "
        f"by {mismatch[worst]:.2f} W/m2 at {raw.index[worst]}, tolerance "
        f"{tolerance_in_watt_per_square_meter} W/m2"
    )


@pytest.mark.base
@pytest.mark.parametrize(
    "weather_file",
    sorted(
        (
            pathlib.Path(__file__).resolve().parent.parent
            / "hisim"
            / "inputs"
            / "weather"
            / "NSRDB"
        ).glob("*/*.dat")
    ),
    ids=lambda path: path.parent.name,
)
def test_every_shipped_hourly_nsrdb_file_closes_its_irradiance_balance(weather_file: pathlib.Path) -> None:
    """Direct normal x cos(zenith) + diffuse equals global horizontal at each hourly NSRDB file's timestamps.

    Catches a file whose ``Minute`` column or reader timestamp disagrees with the instant the irradiance was
    measured (Seville is a PVGIS typical year sampled at hh:10 UTC; labelling it hh:30 leaves a 24.4 W/m2
    daylight RMSE and a 52.6 W/m2 peak mismatch).
    """
    source_stem = str(weather_file.with_suffix(""))
    city = weather_file.parent.name
    station = calculation.get_coordinates(source_stem, weather.WeatherDataSourceEnum.NSRDB)
    raw = calculation.read_nsrdb_data(source_stem, 2019)
    expected_minute = 10 if city == "Seville" else 30
    assert raw.index[0].minute == expected_minute and raw.index[-1].minute == expected_minute, (
        f"{city}: expected hh:{expected_minute:02d} timestamps, got {raw.index[0]} .. {raw.index[-1]}"
    )
    zenith = pvlib.solarposition.get_solarposition(
        raw.index, float(station["latitude"]), float(station["longitude"])
    )["apparent_zenith"]
    direct_horizontal = raw["DNI"].to_numpy(dtype=float) * np.cos(np.radians(zenith.to_numpy()))
    reconstructed = direct_horizontal + raw["DHI"].to_numpy(dtype=float)
    ghi = raw["GHI"].to_numpy(dtype=float)
    mismatch = np.abs(reconstructed - ghi)
    daylight = ghi > 0.0
    assert bool(daylight.any()), f"{city}: expected daylight rows with positive GHI"
    daylight_rmse_in_watt_per_square_meter = float(np.sqrt((mismatch[daylight] ** 2).mean()))
    worst = int(mismatch.argmax())
    # Real NSRDB files close to ~0.44 W/m2 RMSE (1.4 W/m2 max; a 1-minute error raises RMSE above 1.2 W/m2).
    # PVGIS Seville closes to 0.98 W/m2 RMSE (4.6 W/m2 max, slightly wider because six months of that TMY sit on
    # 1-day-shifted calendar dates: April, July and November one day later; August, September and December one day earlier).
    max_rmse_in_watt_per_square_meter = 1.5 if city == "Seville" else 1.0
    max_peak_in_watt_per_square_meter = 5.0 if city == "Seville" else 2.0
    assert daylight_rmse_in_watt_per_square_meter < max_rmse_in_watt_per_square_meter, (
        f"{city}: daylight irradiance closure RMSE is "
        f"{daylight_rmse_in_watt_per_square_meter:.2f} W/m2 (expected < {max_rmse_in_watt_per_square_meter:.1f} W/m2)"
    )
    assert float(mismatch[worst]) < max_peak_in_watt_per_square_meter, (
        f"{city}: direct normal x cos(zenith) + diffuse differs from global horizontal "
        f"by {mismatch[worst]:.2f} W/m2 at {raw.index[worst]} (expected < {max_peak_in_watt_per_square_meter:.1f} W/m2)"
    )

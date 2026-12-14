"""Tests for the PV producer: the layering rule it obeys, its fingerprint, and the chain to the weather.

The PV series is the second artifact keyed under ``roadmap/cache_service_spec.md`` §3, and the first one
that is computed from another artifact. That makes one promise worth pinning beyond the ones the weather
already carries: the keys chain. The PV series depends on the weather series, so a change to the weather
-- its code, its data file, its location -- has to reach the PV entry, and it does so through the
artifact key the weather publishes and the PV DTO carries as key material, not through anything the PV
knows about weather. Without that, a corrected irradiance would silently keep serving the PV series
computed from the old one, which is exactly the shape of the #628 finding this scheme exists for.

The other tests here are the PV counterparts of the weather's: the import closure stays small and free of
component machinery, so hashing all of it is affordable, and an edit to the producer's own source moves
its fingerprint with no version constant anywhere.
"""

import dataclasses
import importlib
import pathlib
import sys
from types import ModuleType
from typing import Any, ClassVar, Dict, List, Optional

import numpy as np
import pandas as pd
import pvlib
import pytest

from hisim.caching import CacheKey, CanonicalJson, Fingerprints, ImportClosure, ProducerLayering
from hisim.components.generic_pv_system import calculation as pv_calculation
from hisim.components.generic_pv_system.calculation import (
    ARTIFACT_KIND,
    PVLibModuleAndInverterEnum,
    PVStringLayoutError,
    PvSeriesInputs,
    PvWeatherSeries,
    StringInverterFamily,
)
from hisim.components.weather import WeatherDataSourceEnum
from hisim.components.weather.calculation import WeatherSeriesInputs
from hisim.components.weather import calculation as weather_calculation

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"

#: The microinverter the rooftop preset used before the string-inverter family. Kept here for the
#: per-module model's tests and for the check that the two models never share a cache entry.
OLD_MICROINVERTER_NAME = "Enphase Energy Inc : IQ8P-3P-72-E-DOM-US [208V]"


class ProducerCopy:
    """A copy of a real producer module in a package of its own, so a test may edit it.

    The point of copying rather than writing a toy module is that the fingerprint is measured on the
    code that actually computes the artifact: a test that only proves a synthetic module's hash moves
    would pass even if the real producer had been made unhashable. The copy lives under its own root
    package, which is also the root the closure is computed against, so the real ``hisim`` imports
    inside it are recorded as outside names rather than followed.
    """

    def __init__(self, root: str, module: ModuleType, directory: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Write the package and put it on the import path for the test's lifetime.

        Args:
            root: the package name the copy lives under; unique per test.
            module: the producer module to copy.
            directory: the directory to write the package into.
            monkeypatch: used to extend ``sys.path``.
        """
        self.root = root
        self.directory = directory / root
        self.directory.mkdir()
        (self.directory / "__init__.py").write_text("", encoding="utf-8")
        self.write(pathlib.Path(module.__file__ or "").read_text(encoding="utf-8"))
        monkeypatch.syspath_prepend(str(directory))

    def write(self, source: str) -> None:
        """Write or overwrite the copied producer's source.

        Args:
            source: the source.
        """
        (self.directory / "producer.py").write_text(source, encoding="utf-8")

    def source(self) -> str:
        """Return the copied producer's current source.

        Returns:
            str: the source.
        """
        return (self.directory / "producer.py").read_text(encoding="utf-8")

    def load(self) -> ModuleType:
        """Import the copied producer freshly.

        Returns:
            ModuleType: the imported module.
        """
        for name in list(sys.modules):
            if name == self.root or name.startswith(self.root + "."):
                del sys.modules[name]
        importlib.invalidate_caches()
        return importlib.import_module(f"{self.root}.producer")

    def code_fingerprint(self) -> str:
        """Return the code fingerprint of the copy as it stands on disk.

        Returns:
            str: the fingerprint.
        """
        return Fingerprints.code(ImportClosure.of(self.load(), root_package=self.root))

    def digest_of(self, artifact_kind: str, dto: Any) -> str:
        """Return the key digest a DTO gets from the copied producer's code.

        Args:
            artifact_kind: the artifact kind to key under.
            dto: the calculation's inputs. The DTO class is the real one; only the code the key is
                fingerprinted from comes from the copy.

        Returns:
            str: the digest.
        """
        closure = ImportClosure.of(self.load(), root_package=self.root)
        return CacheKey(
            artifact_kind=artifact_kind,
            code_fingerprint=Fingerprints.code(closure),
            third_party_fingerprint=Fingerprints.third_party(closure),
            dto_json=CanonicalJson.dumps(dto),
        ).digest


def weather_inputs(**overrides: Any) -> WeatherSeriesInputs:
    """A baseline weather DTO for the Aachen test reference year, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        WeatherSeriesInputs: the DTO.
    """
    baseline: Dict[str, Any] = {
        "data_source": WeatherDataSourceEnum.DWD_TRY,
        "source_content_hash": "0" * 64,
        "year": 2021,
        "seconds_per_timestep": 900,
        "latitude_in_degrees": 50.78,
        "longitude_in_degrees": 6.09,
        "source_path": "/home/somebody/HiSim/hisim/inputs/weather/aachen_center",
    }
    baseline.update(overrides)
    return WeatherSeriesInputs(**baseline)


def calculation_inputs(**overrides: Any) -> PvSeriesInputs:
    """A baseline PV DTO for the default rooftop array, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        PvSeriesInputs: the DTO.
    """
    series = np.zeros(96)
    zero_weather = PvWeatherSeries.of(
        dni_extra=series,
        dni=series,
        dhi=series,
        ghi=series,
        azimuth=series,
        apparent_zenith=series,
        temperature=series,
        wind_speed=series,
    )
    baseline: Dict[str, Any] = {
        "weather_artifact_key": "a" * 64,
        "module_database": PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE,
        "module_name": "Trina Solar TSM-435NE09RC.05",
        "inverter_database": PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE,
        "inverter_name": StringInverterFamily.HOUSEHOLD_STRING_INVERTERS.value,
        "array_peak_power_in_watt": 10000.0,
        "integrate_inverter": True,
        "load_module_data": False,
        "module_database_content_hash": "b" * 64,
        "inverter_database_content_hash": "c" * 64,
        "tilt_in_degrees": 30.0,
        "azimuth_in_degrees": 180.0,
        "number_of_timesteps": 96,
        "window_start": "2021-01-01T00:00:00",
        "module_database_path": "/home/somebody/HiSim/hisim/inputs/photovoltaic/cec_modules.csv",
        "inverter_database_path": "/home/somebody/HiSim/hisim/inputs/photovoltaic/cec_inverters.csv",
        "weather_series": zero_weather,
        "year_weather_series": zero_weather,
    }
    baseline.update(overrides)
    return PvSeriesInputs(**baseline)


def digest_of(inputs: PvSeriesInputs) -> str:
    """The cache key digest the PV component would look its series up under.

    Args:
        inputs: the calculation's inputs.

    Returns:
        str: the digest.
    """
    return CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, inputs).digest


@pytest.mark.base
def test_the_producer_obeys_the_layering_rule() -> None:
    """The producer imports nothing from the component or simulator machinery, and little else.

    This is the lint the whole scheme rests on (spec §3): the fingerprint hashes 100% of the closure,
    which is only affordable because the closure is tiny. It is asserted as an exact set rather than a
    mere absence of violations, so that an import which quietly drags a frequently edited module into
    the closure -- and would therefore throw every cached PV series away on every edit to it -- has to
    be justified here. ``hisim.utils`` is the one this producer had to be kept away from: it is where
    the paths of the module databases live, which is why the component resolves them and passes them
    in.

    Catches: a producer reaching for ``Component``, ``loadtypes``, ``utils`` or the singleton
    repository, which would make it uncallable without a simulator and its key hostage to unrelated
    edits.
    """
    closure = ImportClosure.of(pv_calculation)

    ProducerLayering.check(closure)
    assert not ProducerLayering.violations(closure)
    assert set(closure.package_modules) == {
        "hisim.components.generic_pv_system.calculation",
        "hisim.caching.keys",
    }, (
        "every HiSim module in the closure is hashed into the PV's cache key, so adding one means its "
        "edits invalidate every cached PV series; pass plain values through the DTO instead"
    )
    assert set(closure.third_party_top_levels) == {"numpy", "pandas", "pvlib"}
    assert not closure.dynamic_import_sites


@pytest.mark.base
def test_an_edit_to_the_producer_changes_its_code_fingerprint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One changed constant in the producer's own source is a different fingerprint, with no bump anywhere.

    The edit is the kind #628 made: a constant inside the calculation. Under the old key nothing about
    it reached the filename, so a restored CI cache kept serving the series computed before the fix;
    under this key the series is filed somewhere else the moment the line changes.

    Catches: a fingerprint that hashes anything other than the producer's current source -- a module
    name, an mtime, a stale ``__pycache__`` -- which would put the staleness back.
    """
    probe = ProducerCopy("pv_producer_probe", pv_calculation, tmp_path, monkeypatch)
    before = probe.code_fingerprint()

    source = probe.source()
    edited = source.replace("ALBEDO: float = 0.2", "ALBEDO: float = 0.25")
    assert edited != source, "the line the edit targets has moved; point this test at another constant"
    probe.write(edited)

    assert probe.code_fingerprint() != before


@pytest.mark.base
def test_the_weather_reaches_the_pv_key_only_through_the_artifact_key() -> None:
    """The upstream artifact is a reference in the key and a payload beside it (spec §3.1).

    The PV series is a function of the weather series, and this is the whole of how that dependency is
    expressed: one string of key material. The arrays themselves travel as payload, excluded from the
    key -- hashing a year of floats per lookup would cost more than the calculation it saves.

    Catches: the reference falling out of the DTO (a weather change serving stale PV values, the #628
    failure one level down), and the payload arrays creeping into the key material (a key that is
    expensive to build and impossible to compute without the weather first).
    """
    baseline = calculation_inputs()
    other_weather = calculation_inputs(weather_artifact_key="d" * 64)

    assert digest_of(baseline) != digest_of(other_weather)

    material = CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, baseline).material
    assert '"weather_artifact_key":"' + "a" * 64 + '"' in material
    assert "weather_series" not in material, "the weather arrays are payload; only their key is material"


@pytest.mark.base
def test_an_edit_to_the_weather_producer_moves_the_pv_key(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chain end to end: edit the weather calculation, and the PV entry is a different entry.

    This is the Merkle property the spec asks for, exercised rather than asserted: the weather's key
    is built from a copy of the real weather producer, the copy's direct normal irradiance is changed
    the way #628 changed it, and the resulting weather digest -- the string the weather component
    publishes and the PV DTO carries -- is followed into the PV key.

    Catches: a PV key that pins the weather by configuration rather than by artifact, which is what
    ``weather_identity`` used to do and what let a corrected irradiance leave every downstream cache
    entry in place.
    """
    probe = ProducerCopy("weather_producer_probe_for_pv", weather_calculation, tmp_path, monkeypatch)
    inputs = weather_inputs()
    weather_key_before = probe.digest_of(weather_calculation.ARTIFACT_KIND, inputs)

    source = probe.source()
    edited = source.replace("zenith_tol_in_degrees: float = 87.0", "zenith_tol_in_degrees: float = 88.0")
    assert edited != source, "the line the edit targets has moved; point this test at another constant"
    probe.write(edited)
    weather_key_after = probe.digest_of(weather_calculation.ARTIFACT_KIND, inputs)

    assert weather_key_before != weather_key_after
    assert digest_of(calculation_inputs(weather_artifact_key=weather_key_before)) != digest_of(
        calculation_inputs(weather_artifact_key=weather_key_after)
    )


@pytest.mark.base
def test_what_changes_the_series_changes_the_key() -> None:
    """Every field of the DTO moves the key, because every field decides the numbers.

    Catches: a field that decides the series being dropped from the DTO, which would serve one array's
    series for another -- a differently tilted array, another module, an inverter that was bypassed.
    """
    baseline = calculation_inputs()

    assert digest_of(baseline) != digest_of(calculation_inputs(tilt_in_degrees=35.0))
    assert digest_of(baseline) != digest_of(calculation_inputs(azimuth_in_degrees=170.0))
    assert digest_of(baseline) != digest_of(calculation_inputs(array_peak_power_in_watt=22272.28))
    assert digest_of(baseline) != digest_of(calculation_inputs(module_name="Hanwha HSL60P6-PA-4-250T [2013]"))
    another_inverter = calculation_inputs(inverter_name="ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_")
    assert digest_of(baseline) != digest_of(another_inverter)
    assert digest_of(baseline) != digest_of(calculation_inputs(integrate_inverter=False))
    assert digest_of(baseline) != digest_of(calculation_inputs(load_module_data=True))
    assert digest_of(baseline) != digest_of(
        calculation_inputs(module_database=PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE)
    )
    assert digest_of(baseline) != digest_of(
        calculation_inputs(inverter_database=PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE)
    )
    assert digest_of(baseline) != digest_of(calculation_inputs(number_of_timesteps=10080))
    # A July week reads other weather values than a January week of the same length under the same
    # weather artifact key, which names the weather's whole year.
    assert digest_of(baseline) != digest_of(calculation_inputs(window_start="2021-07-01T00:00:00"))


@pytest.mark.base
def test_the_string_inverter_key_is_not_the_old_microinverter_key() -> None:
    """A cached microinverter series is never read for the string-inverter array.

    The family name and the array's peak power that chooses the model and the layout enter the key, while
    the microinverter row's key holds no peak power. Catches: a restored CI cache serving a series computed with one
    inverter per module after the preset changed to one string inverter per array.
    """
    old_model = calculation_inputs(inverter_name=OLD_MICROINVERTER_NAME, array_peak_power_in_watt=None)
    assert digest_of(old_model) != digest_of(calculation_inputs())


@pytest.mark.base
def test_the_databases_enter_the_key_by_their_contents_and_not_by_their_paths() -> None:
    """Two checkouts of the same module table share a key; two different tables do not.

    Spec §3.1: an input data file is referenced by content hash, and the path travels as a payload
    field. That is what lets a laptop, the cluster and a container share one entry, and what makes an
    edited module or inverter database invalidate everything computed from it without any version
    discipline.

    Catches: the paths slipping back into the key (no cross-machine hit ever again), or the content
    hashes falling out of it (an edited database served from the old entry).
    """
    here = calculation_inputs()
    there = calculation_inputs(
        module_database_path="/opt/container/hisim/inputs/photovoltaic/cec_modules.csv",
        inverter_database_path="/opt/container/hisim/inputs/photovoltaic/cec_inverters.csv",
    )
    other_modules = calculation_inputs(module_database_content_hash="e" * 64)
    other_inverters = calculation_inputs(inverter_database_content_hash="f" * 64)

    assert digest_of(here) == digest_of(there)
    assert digest_of(here) != digest_of(other_modules)
    assert digest_of(here) != digest_of(other_inverters)

    material = CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, here).material
    assert "/home/somebody" not in material


@pytest.mark.base
def test_the_content_hash_reads_the_file_and_refuses_a_missing_one(tmp_path: pathlib.Path) -> None:
    """A database's bytes decide its hash, and a path that names nothing is an error rather than a None.

    Silently hashing a missing file to nothing would file two different databases under one key, which
    is the one outcome a content hash exists to prevent. Fetching the databases online has no file at
    all, and says so with ``None``; the pvlib version then stands for them in the key's third-party
    fingerprint.
    """
    database = tmp_path / "cec_modules.csv"
    database.write_text("Name,I_mp_ref\nA,5\n", encoding="utf-8")
    before = pv_calculation.content_hash(str(database))

    database.write_text("Name,I_mp_ref\nA,6\n", encoding="utf-8")

    assert before != pv_calculation.content_hash(str(database))
    assert pv_calculation.content_hash(None) is None
    with pytest.raises(FileNotFoundError, match="names no file that exists"):
        pv_calculation.content_hash(str(tmp_path / "nothing_here.csv"))


@pytest.mark.base
def test_the_dto_holds_nothing_that_does_not_decide_the_series() -> None:
    """Only what decides the series is a field: the array's peak power, but not its price or identity.

    The produced series is a *ratio*, which the component multiplies by the configured power in
    ``i_simulate``; the peak power is key material nevertheless, because a string inverter's model,
    count and string voltage are derived from it. Cost, CO2, the share the array was sized with and
    identity fields decide no physics result (spec §3.1), and ``weather_identity`` is superseded by
    the artifact key, which covers the weather's code and data as well as its configuration.

    Catches: the whole ``PVSystemConfig`` being poured into the DTO, which is how the legacy key
    worked and why repricing a fuel used to invalidate a year of pvlib, and a peak power that stops
    reaching the key although the inverter layout depends on it.
    """
    fields = {field.name for field in dataclasses.fields(PvSeriesInputs)}
    assert "array_peak_power_in_watt" in fields

    assert not fields & {
        "power_in_watt",
        "share_of_maximum_pv_potential",
        "source_weight",
        "location",
        "time",
        "predictive_control",
        "prediction_horizon",
        "component_id",
        "weather_identity",
        "device_co2_footprint_in_kg",
        "investment_costs_in_euro",
        "lifetime_in_years",
        "maintenance_costs_in_euro_per_year",
        "subsidy_as_percentage_of_investment_costs",
    }
    material = CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, calculation_inputs()).material
    assert '"array_peak_power_in_watt":10000.0' in material
    for absent in ("cost", "co2", "component_id", "weather_identity", "share_of_maximum_pv_potential"):
        assert absent not in material


@pytest.mark.base
def test_the_producer_refuses_a_weather_payload_that_does_not_match_the_key() -> None:
    """The artifact's length is key material, so the payload has to be as long as the key promises.

    Catches: a component that keys for a week and hands over a year (or the reverse), which would file
    a series of the wrong length under a key nothing else would ever recompute.
    """
    series = np.zeros(48)
    mismatched = calculation_inputs(
        number_of_timesteps=96,
        weather_series=PvWeatherSeries.of(
            dni_extra=series,
            dni=series,
            dhi=series,
            ghi=series,
            azimuth=series,
            apparent_zenith=series,
            temperature=series,
            wind_speed=series,
        ),
    )

    with pytest.raises(ValueError, match="48 values"):
        pv_calculation.produce_pv_series(mismatched)


class ClearSkyDay:
    """A clear-sky summer day in Aachen at 900 s, as the PV producer's inputs, for the solar power column's tests."""

    #: The site of the test reference year the twins run on.
    LATITUDE_IN_DEGREES: ClassVar[float] = 50.78
    LONGITUDE_IN_DEGREES: ClassVar[float] = 6.09

    @classmethod
    def weather(cls, air_temperature_in_celsius: float = 20.0) -> PvWeatherSeries:
        """The clear-sky weather of 21 June 2021 in Aachen at 900 s, at one air temperature and 2 m/s wind.

        Args:
            air_temperature_in_celsius: the air temperature of every timestep, in °C.

        Returns:
            PvWeatherSeries: the eight series, computed by pvlib's clear-sky model.
        """
        times = pd.date_range("2021-06-21", periods=96, freq="900s", tz="Europe/Berlin")
        location = pvlib.location.Location(cls.LATITUDE_IN_DEGREES, cls.LONGITUDE_IN_DEGREES)
        position = location.get_solarposition(times)
        clear_sky = location.get_clearsky(times)
        return PvWeatherSeries.of(
            dni_extra=pvlib.irradiance.get_extra_radiation(times).to_numpy(),
            dni=clear_sky["dni"].to_numpy(),
            dhi=clear_sky["dhi"].to_numpy(),
            ghi=clear_sky["ghi"].to_numpy(),
            azimuth=position["azimuth"].to_numpy(),
            apparent_zenith=position["apparent_zenith"].to_numpy(),
            temperature=np.full(96, air_temperature_in_celsius),
            wind_speed=np.full(96, 2.0),
        )

    @classmethod
    def inputs(cls) -> PvSeriesInputs:
        """The default rooftop array's inputs on 21 June 2021, with the bundled CEC databases and clear-sky weather.

        The day also stands for its weather year, so the hot-cell design temperature is the day's hottest cell.

        Returns:
            PvSeriesInputs: the DTO, its weather computed by pvlib's clear-sky model.
        """
        from hisim import utils  # pylint: disable=import-outside-toplevel

        paths = utils.HISIMPATH["photovoltaic"]
        day = cls.weather()
        return calculation_inputs(
            module_database_path=str(paths["cec_modules"]),
            inverter_database_path=str(paths["cec_inverters"]),
            window_start="2021-06-21T00:00:00",
            weather_series=day,
            year_weather_series=day,
        )


@pytest.mark.base
def test_the_solar_power_column_is_the_irradiance_on_the_modules_per_watt_peak() -> None:
    """The solar column is the plane-of-array irradiance times module area over module peak power; zero at night.

    Catches: a solar power that is not the irradiance the performance model computes from, a module area or peak
    power taken from elsewhere than the module's database row, and a NaN left at night.
    """
    inputs = ClearSkyDay.inputs()
    frame = pv_calculation.produce_pv_series(inputs)
    module = pv_calculation.read_module(inputs)
    poa_irrad, _, _ = pv_calculation.calculate_irradiance(inputs, inputs.weather_series)
    poa_global = np.nan_to_num(np.asarray(poa_irrad["poa_global"], dtype=float))

    assert list(frame.columns) == [column.value for column in pv_calculation.PvSeriesColumn]
    assert pv_calculation.module_area_and_peak_power(inputs, module) == pytest.approx((1.98, 435.16))
    solar = frame[pv_calculation.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value].to_numpy()
    np.testing.assert_allclose(solar, poa_global * 1.98 / 435.16, rtol=1e-12, atol=0.0)
    assert not np.isnan(solar).any() and solar[0] == 0.0 and solar.max() > 2.0


@pytest.mark.base
def test_a_sandia_module_has_its_database_area_and_its_mpp_current_times_voltage_as_peak_power() -> None:
    """A Sandia module's area is its ``Area`` column and its peak power its ``Impo`` times its ``Vmpo``.

    The Sandia row "Hanwha HSL60P6-PA-4-250T [2013]" states 1.65 m², 8.0822 A and 29.2011 V, so 236.01 W (not
    the 250 W of its name). Catches: the Sandia branch reading other columns than the performance model divides
    by, which would give the solar power column a different denominator than the AC power column.
    """
    from hisim import utils  # pylint: disable=import-outside-toplevel

    inputs = calculation_inputs(
        module_database=PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
        module_name="Hanwha HSL60P6-PA-4-250T [2013]",
        module_database_path=str(utils.HISIMPATH["photovoltaic"]["sandia_modules_new"]),
    )
    module = pv_calculation.read_module(inputs)
    area_in_square_meter, peak_power_in_watt = pv_calculation.module_area_and_peak_power(inputs, module)
    assert area_in_square_meter == 1.65
    assert peak_power_in_watt == pytest.approx(236.01, abs=0.005)


@pytest.mark.base
def test_the_ac_power_column_is_unchanged_and_below_the_solar_power() -> None:
    """The AC power ratio is the performance model's own, and the modules convert 15 to 25 % of the sun at noon.

    Catches: an AC power ratio that the solar column changed (every PV KPI would move), and a solar power so small
    that the array's loss turned negative.
    """
    inputs = ClearSkyDay.inputs()
    frame = pv_calculation.produce_pv_series(inputs)
    module = pv_calculation.read_module(inputs)
    layout = pv_calculation.string_array_layout(inputs, module)
    ac_ratio = frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy()
    solar = frame[pv_calculation.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value].to_numpy()

    irradiance = pv_calculation.calculate_irradiance(inputs, inputs.weather_series)
    np.testing.assert_array_equal(
        ac_ratio,
        pv_calculation.simulate_cec(
            inputs, inputs.weather_series, module, layout.inverter, irradiance, layout=layout
        ).ac_power_ratios,
    )
    assert (solar - ac_ratio >= 0.0).all()
    noon = int(np.argmax(solar))
    assert 0.15 < ac_ratio[noon] / solar[noon] < 0.25


class SplitOfTheLoss:
    """Helpers for the tests of the DC power column, which splits the array's loss into the modules' and the inverter's."""

    @staticmethod
    def columns(inputs: PvSeriesInputs) -> Dict[str, np.ndarray]:
        """The three columns of the produced frame, by their enum member's name.

        Args:
            inputs: the calculation's inputs.

        Returns:
            The AC, DC and solar power ratio per timestep.
        """
        frame = pv_calculation.produce_pv_series(inputs)
        return {column.name: frame[column.value].to_numpy() for column in pv_calculation.PvSeriesColumn}

    @staticmethod
    def sandia(inputs: PvSeriesInputs) -> PvSeriesInputs:
        """The same inputs with the Sandia module "Hanwha HSL60P6-PA-4-250T [2013]" behind the same inverter.

        Args:
            inputs: the calculation's inputs.

        Returns:
            The inputs of the Sandia performance model.
        """
        from hisim import utils  # pylint: disable=import-outside-toplevel

        return dataclasses.replace(
            inputs,
            module_database=PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
            module_name="Hanwha HSL60P6-PA-4-250T [2013]",
            module_database_path=str(utils.HISIMPATH["photovoltaic"]["sandia_modules_new"]),
        )


@pytest.mark.base
@pytest.mark.parametrize("model", ["cec", "sandia"])
def test_the_dc_power_lies_between_the_sun_and_the_ac_power_in_every_step(model: str) -> None:
    """Sun >= DC >= AC per step and DC >= 0, in both performance models.

    The module loss (sun minus DC) and the inverter loss (DC minus AC) are therefore never negative, and the AC power
    is below 0 only by the string inverters' standby draw (one Pnt per inverter, not per module). Catches: a DC column
    taken after the inverter, a NaN at night, and a standby draw scaled by the number of modules.
    """
    inputs = ClearSkyDay.inputs() if model == "cec" else SplitOfTheLoss.sandia(ClearSkyDay.inputs())
    columns = SplitOfTheLoss.columns(inputs)
    ac_ratio, dc_ratio, solar = columns["AC_POWER_RATIO"], columns["DC_POWER_RATIO"], columns["SOLAR_POWER_ON_MODULES_RATIO"]
    module = pv_calculation.read_module(inputs)
    layout = pv_calculation.string_array_layout(inputs, module)
    standby_ratio = -layout.number_of_inverters * float(layout.inverter["Pnt"]) / layout.array_peak_power_in_watt

    assert not np.isnan(dc_ratio).any()
    assert (dc_ratio >= 0.0).all()
    assert (solar >= dc_ratio).all()
    assert (dc_ratio >= ac_ratio).all()
    assert ac_ratio.min() >= standby_ratio - 1e-15
    noon = int(np.argmax(solar))
    assert 0.95 < ac_ratio[noon] / dc_ratio[noon] < 1.0


@pytest.mark.base
@pytest.mark.parametrize("model", ["cec", "sandia"])
def test_without_an_inverter_the_dc_power_is_the_ac_power(model: str) -> None:
    """With ``integrate_inverter`` false the DC column equals the AC column, so the inverter loses nothing.

    Catches: a DC power that differs from the AC power when no inverter is simulated, which would book an inverter
    loss for an array without one.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), integrate_inverter=False, array_peak_power_in_watt=None)
    if model == "sandia":
        inputs = SplitOfTheLoss.sandia(inputs)
    columns = SplitOfTheLoss.columns(inputs)
    np.testing.assert_array_equal(columns["DC_POWER_RATIO"], columns["AC_POWER_RATIO"])
    assert columns["DC_POWER_RATIO"].max() > 0.5


@pytest.mark.base
def test_the_dc_and_ac_power_ratios_follow_the_inverter_model_and_are_nan_free() -> None:
    """``dc_and_ac_power_ratios`` divides by the peak power, runs pvlib's Sandia inverter, and maps NaN to 0.

    380 W DC at 40 V into the explicitly named Enphase IQ8P microinverter give 0.873 DC and 0.850 AC per watt peak
    of a 435.16 W module; 1 W DC is below the inverter's start-up power of 1.87 W, so the AC power is its standby
    draw of -0.045 W; NaN (a night step) gives 0.0 in both. Without the inverter the AC ratio is a copy of the DC
    ratio. Catches: a ratio divided by something else than the module's peak power, and a NaN left in either column.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), inverter_name=OLD_MICROINVERTER_NAME)
    inverter = pv_calculation.read_inverter(inputs)
    voltage_in_volt = np.array([40.0, 40.0, np.nan])
    power_in_watt = np.array([380.0, 1.0, np.nan])

    ratios = pv_calculation.dc_and_ac_power_ratios(inputs, inverter, voltage_in_volt, power_in_watt, 435.16)
    np.testing.assert_allclose(ratios.dc_power_ratios, [380.0 / 435.16, 1.0 / 435.16, 0.0], rtol=1e-12)
    np.testing.assert_allclose(ratios.ac_power_ratios, [0.850150, -0.045 / 435.16, 0.0], rtol=1e-5)

    without = pv_calculation.dc_and_ac_power_ratios(
        dataclasses.replace(inputs, integrate_inverter=False), inverter, voltage_in_volt, power_in_watt, 435.16
    )
    np.testing.assert_array_equal(without.ac_power_ratios, without.dc_power_ratios)
    np.testing.assert_allclose(without.dc_power_ratios, [380.0 / 435.16, 1.0 / 435.16, 0.0], rtol=1e-12)


class StringArray:
    """A clear-sky day with the bundled CEC databases, at an array peak power the test chooses."""

    @staticmethod
    def inputs(array_peak_power_in_watt: float) -> PvSeriesInputs:
        """Return the rooftop inputs of the clear-sky day with the array's peak power set.

        Args:
            array_peak_power_in_watt: the array's installed peak power, in W.

        Returns:
            PvSeriesInputs: the inputs of the producer and the layout rule.
        """
        return dataclasses.replace(ClearSkyDay.inputs(), array_peak_power_in_watt=array_peak_power_in_watt)

    @staticmethod
    def energy_in_kwh(frame: Any, column: pv_calculation.PvSeriesColumn, array_peak_power_in_watt: float) -> float:
        """Return the day's energy of one power-ratio column, in kWh, at 900 s resolution.

        Args:
            frame: the produced frame.
            column: the column to integrate.
            array_peak_power_in_watt: the array's installed peak power, in W.

        Returns:
            float: the day's energy in kWh.
        """
        return float(frame[column.value].sum() * array_peak_power_in_watt * 0.25 / 1000.0)

    @staticmethod
    def layout(array_peak_power_in_watt: float) -> pv_calculation.StringArrayLayout:
        """Return the layout the family gets for an array of the clear-sky day.

        Args:
            array_peak_power_in_watt: the array's installed peak power, in W.

        Returns:
            StringArrayLayout: the derived layout.
        """
        inputs = StringArray.inputs(array_peak_power_in_watt)
        return pv_calculation.string_array_layout(inputs, pv_calculation.read_module(inputs))

    @staticmethod
    def family_ratings() -> List[pv_calculation.InverterModelRating]:
        """Return the household family's models with the ``Paco`` the bundled CEC file gives them.

        Returns:
            List[InverterModelRating]: one rating per family model, smallest to largest.
        """
        models = pv_calculation.StringInverterDesign.FAMILY_MODELS[StringInverterFamily.HOUSEHOLD_STRING_INVERTERS]
        parameters = pv_calculation.cec_inverter_parameters(
            ClearSkyDay.inputs(), [model.name for model in models], pv_calculation.StringInverterDesign.INVERTER_MODEL_COLUMNS
        )
        return [pv_calculation.InverterModelRating(model.name, parameters[model.name]["Paco"], model.phases) for model in models]


@pytest.mark.base
def test_only_a_family_name_selects_the_string_inverter_layout() -> None:
    """A family name selects the array layout; a database row keeps the per-module calculation.

    Catches: an explicitly named inverter (the Sandia setup, a microinverter chosen by an author)
    being silently routed through the array-sizing rule, or the family falling through to a database
    lookup that cannot find it.
    """
    assert pv_calculation.string_inverter_family_of(StringInverterFamily.HOUSEHOLD_STRING_INVERTERS.value) is (
        StringInverterFamily.HOUSEHOLD_STRING_INVERTERS
    )
    assert pv_calculation.string_inverter_family_of(OLD_MICROINVERTER_NAME) is None
    with pytest.raises(KeyError, match="names no string-inverter family"):
        pv_calculation.string_array_layout(
            dataclasses.replace(StringArray.inputs(10000.0), inverter_name=OLD_MICROINVERTER_NAME),
            pv_calculation.read_module(StringArray.inputs(10000.0)),
        )


@pytest.mark.base
def test_the_peak_power_decides_the_series_only_for_a_simulated_family() -> None:
    """Only a family with the inverter simulated reads the peak power; a named row and no inverter do not.

    Catches: the peak power entering the key of a microinverter row, whose series is the same for every
    array size, which splits one cache entry into one per size.
    """
    family = StringInverterFamily.HOUSEHOLD_STRING_INVERTERS.value
    assert pv_calculation.peak_power_decides_the_series(family, True) is True
    assert pv_calculation.peak_power_decides_the_series(family, False) is False
    assert pv_calculation.peak_power_decides_the_series(OLD_MICROINVERTER_NAME, True) is False
    assert pv_calculation.peak_power_decides_the_series(OLD_MICROINVERTER_NAME, False) is False


@pytest.mark.base
def test_a_named_row_has_one_key_for_every_array_size() -> None:
    """The component passes no peak power for a named row, so the producer refuses one and the key holds null.

    Catches: two sizes of the same microinverter array computed and filed twice.
    """
    named = calculation_inputs(inverter_name=OLD_MICROINVERTER_NAME, array_peak_power_in_watt=None)
    material = CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, named).material
    assert '"array_peak_power_in_watt":null' in material
    assert pv_calculation.checked_array_peak_power_in_watt(named) is None
    with pytest.raises(ValueError, match="must be None"):
        pv_calculation.checked_array_peak_power_in_watt(dataclasses.replace(named, array_peak_power_in_watt=10000.0))


@pytest.mark.base
@pytest.mark.parametrize(
    "array_peak_power_in_watt, message",
    [(None, "must be a number, not None"), (float("nan"), "finite number of watts, not nan"), (-1.0, "cannot be negative: -1.0 W")],
)
def test_a_family_refuses_a_missing_or_invalid_peak_power_by_name(array_peak_power_in_watt: Optional[float], message: str) -> None:
    """A family needs a finite, non-negative peak power; anything else is refused with the number.

    Catches: a NaN that used to die in ``math.ceil`` with "cannot convert float NaN to integer", and a negative
    size producing a zero series or a nonsensical layout.
    """
    inputs = calculation_inputs(array_peak_power_in_watt=array_peak_power_in_watt)

    with pytest.raises(ValueError, match=message):
        pv_calculation.checked_array_peak_power_in_watt(inputs)
    with pytest.raises(ValueError, match=message):
        pv_calculation.produce_pv_series(inputs)


@pytest.mark.base
@pytest.mark.parametrize(
    "array_peak_power_in_watt, model_suffix, phases, number_of_inverters, modules_per_string, expected_dc_ac_ratio",
    [
        (2500.0, "SB3.0-1SP-US-40 [240V]", "single-phase", 1, 8, 2500.0 / 3000.0),
        (3000.0, "SB3.0-1SP-US-40 [240V]", "single-phase", 1, 8, 1.0),
        (4747.2, "SB3.8-1SP-US-40 [240V]", "single-phase", 1, 8, 4747.2 / 3800.0),
        (10000.0, "Fronius Symo 10.0-3 480 [480V]", "three-phase", 1, 14, 10000.0 / 9995.0),
        (22000.0, "STP20000TL-US-10 [480V]", "three-phase", 1, 14, 1.1),
        (34000.0, "STP30000TL-US-10 [480V]", "three-phase", 1, 14, 34000.0 / 30000.0),
    ],
)
def test_the_string_inverter_layout_follows_the_peak_power(
    array_peak_power_in_watt: float,
    model_suffix: str,
    phases: str,
    number_of_inverters: int,
    modules_per_string: int,
    expected_dc_ac_ratio: float,
) -> None:
    """Each array gets the owner's layout and a string inside the inverter's voltage window.

    10 kWp gets one three-phase Symo 10.0-3 rather than two single-phase Sunny Boys. 2.5 kWp lies below
    the smallest model and 4 747.2 W in a band no model size brings inside 1.0 to 1.2; both get the layout
    closest to 1.1 instead of a refusal. 34 kWp gets one 30 kW inverter at 1.13, not two. The string's
    MPP voltage at the hottest cells must stay above Mppt_low, at 25 °C below Mppt_high, and its open-circuit
    voltage at -10 °C below Vdcmax. Catches: an inverter sized to one module, a refused array size, a
    count that skips a fitting single inverter, and a string outside the voltage window.
    """
    layout = StringArray.layout(array_peak_power_in_watt)

    assert layout.inverter_name.endswith(model_suffix)
    assert layout.phases.value == phases
    assert layout.number_of_inverters == number_of_inverters
    assert layout.modules_per_string == modules_per_string
    assert layout.dc_ac_ratio == pytest.approx(expected_dc_ac_ratio, abs=1e-9)
    assert layout.array_peak_power_in_watt == array_peak_power_in_watt
    assert layout.string_mpp_at_hot_cells_in_volt >= layout.mppt_low_in_volt
    assert layout.string_mpp_at_stc_in_volt <= layout.mppt_high_in_volt
    assert layout.string_open_circuit_at_cold_in_volt <= layout.max_dc_voltage_in_volt


@pytest.mark.base
def test_the_inverter_choice_prefers_fewest_inverters_then_three_phases_then_the_target_ratio() -> None:
    """The owner's rule inside the DC/AC window, and the closest-to-1.1 fallback outside it.

    With models of 5 kW (single-phase), 9 kW (three-phase) and 10 kW (single-phase): 10 kWp fits one 9 kW at
    1.11 and one 10 kW at 1.0, and takes the three-phase 9 kW although the single-phase one is also in the
    window; 9.5 kWp takes the three-phase 9 kW at 1.056 over the single-phase 10 kW at 0.95, which lies
    outside; 4 kWp lies below every model and gets one 5 kW at 0.8. Catches: a rule that ignores the phases,
    takes two inverters where one fits, or refuses an array no layout brings into the window.
    """
    single, three = pv_calculation.InverterPhases.SINGLE_PHASE, pv_calculation.InverterPhases.THREE_PHASE
    models = [
        pv_calculation.InverterModelRating("five", 5000.0, single),
        pv_calculation.InverterModelRating("nine", 9000.0, three),
        pv_calculation.InverterModelRating("ten", 10000.0, single),
    ]

    assert pv_calculation.choose_inverters(10000.0, models) == pv_calculation.InverterChoice("nine", 1, 10000.0 / 9000.0, three, True)
    assert pv_calculation.choose_inverters(9500.0, models) == pv_calculation.InverterChoice("nine", 1, 9500.0 / 9000.0, three, True)
    assert pv_calculation.choose_inverters(4000.0, models) == pv_calculation.InverterChoice("five", 1, 0.8, single, False)
    # Among single-phase models of the same count the ratio closest to 1.1 wins: 11 kWp fits "ten" at 1.1 only.
    assert pv_calculation.choose_inverters(11000.0, models[:1] + models[2:]).inverter_name == "ten"
    # Two inverters only when no single one fits the window: 11 kWp of "five" models takes two at 1.1.
    assert pv_calculation.choose_inverters(11000.0, models[:1]) == pv_calculation.InverterChoice("five", 2, 1.1, single, True)
    with pytest.raises(ValueError, match="positive peak power"):
        pv_calculation.choose_inverters(0.0, models)


@pytest.mark.base
def test_no_array_size_from_100_w_to_40_kw_is_refused() -> None:
    """Every size in 5 W steps from 100 W to 40 kW gets a layout from the family.

    Before the fix, 3 605 to 3 795 W and 4 565 to 4 995 W raised, because SB3.8/SB3.0 and SB5.0/SB3.8 are more
    than a factor 1.2 apart. Outside the window the ratio is the one closest to 1.1: for 3 700 W one SB3.8 at
    0.974, for 4 750 W one SB3.8 at 1.25. Catches: a refused band coming back, and a fallback that is not the
    closest layout.
    """
    ratings = StringArray.family_ratings()
    choices = {
        float(power): pv_calculation.choose_inverters(float(power), ratings) for power in np.arange(100.0, 40000.0 + 1.0, 5.0)
    }

    assert len(choices) == 7981
    assert choices[3700.0].inverter_name.endswith("SB3.8-1SP-US-40 [240V]")
    assert choices[3700.0].dc_ac_ratio == pytest.approx(3700.0 / 3800.0)
    assert choices[4750.0].inverter_name.endswith("SB3.8-1SP-US-40 [240V]") and not choices[4750.0].inside_window
    assert all(choice.inside_window for power, choice in choices.items() if 5000.0 <= power <= 40000.0)
    for power in (3605.0, 3795.0, 4565.0, 4995.0):
        best = min(
            abs(power / (count * rating.rated_ac_power_in_watt) - 1.1) for rating in ratings for count in range(1, 4)
        )
        assert abs(choices[power].dc_ac_ratio - 1.1) == pytest.approx(best)


@pytest.mark.base
def test_the_inverter_choice_of_a_run_names_power_layout_and_ratio() -> None:
    """The line a run logs names the array's power, the layout and the ratio, and says when it is outside 1.0-1.2.

    ``inverter_choice_of`` is what the component logs on every preparation; it derives nothing for a named row,
    for an array without an inverter, or for 0 W. Catches: an underloaded or overloaded inverter taken in
    silence, which is what tiny arrays and the gap bands did before, and a run that does not say which
    inverters it used.
    """
    outside = pv_calculation.inverter_choice_of(StringArray.inputs(4747.2))
    inside = pv_calculation.inverter_choice_of(StringArray.inputs(10000.0))
    assert outside is not None and inside is not None

    assert not outside.inside_window and inside.inside_window
    assert outside.sentence(4747.2) == (
        "PV string inverters for 4747.20 W of modules: 1 x SMA America: SB3.8-1SP-US-40 [240V] (single-phase), "
        "DC/AC ratio 1.249. No layout of the family reaches a DC/AC ratio between 1.0 and 1.2, so the one closest "
        "to 1.1 is used."
    )
    assert inside.sentence(10000.0) == (
        "PV string inverters for 10000.00 W of modules: 1 x Fronius International GmbH: Fronius Symo 10.0-3 480 "
        "[480V] (three-phase), DC/AC ratio 1.001."
    )
    assert pv_calculation.inverter_choice_of(StringArray.inputs(0.0)) is None
    assert pv_calculation.inverter_choice_of(
        dataclasses.replace(StringArray.inputs(10000.0), inverter_name=OLD_MICROINVERTER_NAME, array_peak_power_in_watt=None)
    ) is None


@pytest.mark.base
def test_the_string_closest_to_vdco_is_chosen_not_the_longest() -> None:
    """Of the valid string lengths the one whose STC voltage is nearest ``Vdco`` wins.

    A 44 V module (38.07 V hot, 56.81 V open-circuit cold) on a 100 to 800 V inverter fits 3 to 14 modules; with
    ``Vdco`` 370 V the target is 8.4 modules, so 8 are chosen, not 14. Catches: a rule that always takes the
    longest valid string, which every row of the layout test happened to agree with.
    """
    module_voltages = pv_calculation.ModuleVoltagesInVolt(
        mpp_at_stc_in_volt=44.0, mpp_at_hot_cells_in_volt=38.071115, open_circuit_at_cold_in_volt=56.811355
    )
    inverter = {"Mppt_low": 100.0, "Mppt_high": 800.0, "Vdcmax": 800.0, "Vdco": 370.0}

    assert pv_calculation.modules_per_string_in_array(module_voltages=module_voltages, inverter=inverter) == 8
    assert pv_calculation.modules_per_string_in_array(module_voltages=module_voltages, inverter={**inverter, "Vdco": 670.0}) == 14


@pytest.mark.base
def test_an_impossible_string_layout_is_refused_with_its_voltage_limits() -> None:
    """A module whose cold open-circuit voltage exceeds Vdcmax before Mppt_low is reached has no layout.

    Catches: a string that silently runs outside the inverter's MPPT window or above its maximum DC
    voltage, which would report AC power for a device that could not start.
    """
    module_voltages = pv_calculation.ModuleVoltagesInVolt(
        mpp_at_stc_in_volt=150.0, mpp_at_hot_cells_in_volt=130.0, open_circuit_at_cold_in_volt=200.0
    )
    inverter = {"Mppt_low": 350.0, "Mppt_high": 480.0, "Vdcmax": 480.0, "Vdco": 400.0}

    with pytest.raises(PVStringLayoutError) as error:
        pv_calculation.modules_per_string_in_array(module_voltages=module_voltages, inverter=inverter)
    message = str(error.value)
    assert "No string" in message and "350.00 V" in message and "480.00 V" in message


@pytest.mark.base
def test_the_cec_mpp_voltage_follows_the_open_circuit_voltage_coefficient() -> None:
    """The CEC module's MPP voltage moves with ``beta_oc`` in V/°C, not with the power coefficient ``gamma_pmp``.

    The default Trina module (44 V, beta_oc -0.131753 V/°C) gives 44 - 0.131753 * 45 = 38.0711 V at 70 °C and
    48.6114 V at -10 °C; the Sandia module uses its own ``Bvmpo``. Catches: a power coefficient in %/°C used as
    a voltage coefficient.
    """
    inputs = ClearSkyDay.inputs()
    module = pv_calculation.read_module(inputs)

    assert float(pv_calculation.module_mpp_voltage_at_cell_temperature_in_volt(inputs, module, 70.0)) == pytest.approx(38.071115)
    assert float(pv_calculation.module_mpp_voltage_at_cell_temperature_in_volt(inputs, module, -10.0)) == pytest.approx(48.611355)
    sandia = SplitOfTheLoss.sandia(inputs)
    sandia_module = pv_calculation.read_module(sandia)
    assert float(pv_calculation.module_mpp_voltage_at_cell_temperature_in_volt(sandia, sandia_module, 35.0)) == pytest.approx(
        float(sandia_module["Vmpo"]) + 10.0 * float(sandia_module["Bvmpo"])
    )


@pytest.mark.base
def test_the_hot_cell_design_temperature_is_the_hottest_cell_of_the_weather_year() -> None:
    """The layout designs against the hottest cell temperature of the year payload, not of the run's window.

    The clear-sky day at 20 °C air reaches 47.0 °C in its cells. Handing the same day at 35 °C air in as the
    year raises the design temperature by the 15 K of air, for the same simulated day. Catches: a constant
    hot-cell temperature without a source, and a design value that depends on which week is simulated.
    """
    inputs = StringArray.inputs(10000.0)
    hot_year = dataclasses.replace(inputs, year_weather_series=ClearSkyDay.weather(air_temperature_in_celsius=35.0))
    year = hot_year.year_weather_series
    poa_global = np.asarray(pv_calculation.calculate_irradiance(hot_year, year)[0]["poa_global"], dtype=float)
    expected = float(np.nanmax(pv_calculation.cell_temperature_in_celsius(hot_year, year, poa_global)))

    assert pv_calculation.hottest_cell_temperature_in_celsius(inputs) == pytest.approx(47.0, abs=0.05)
    assert pv_calculation.hottest_cell_temperature_in_celsius(hot_year) == pytest.approx(expected)
    assert expected == pytest.approx(pv_calculation.hottest_cell_temperature_in_celsius(inputs) + 15.0)
    layout = pv_calculation.string_array_layout(hot_year, pv_calculation.read_module(hot_year))
    assert layout.hottest_cell_temperature_in_celsius == pytest.approx(expected)
    module = pv_calculation.read_module(hot_year)
    assert layout.string_mpp_at_hot_cells_in_volt == pytest.approx(
        14 * float(pv_calculation.module_mpp_voltage_at_cell_temperature_in_volt(hot_year, module, expected))
    )
    with pytest.raises(ValueError, match="no daylight timestep"):
        pv_calculation.hottest_cell_temperature_in_celsius(dataclasses.replace(inputs, year_weather_series=calculation_inputs().weather_series))


@pytest.mark.base
def test_the_cell_temperature_is_the_performance_models_own() -> None:
    """The CEC model's cells follow PVsyst, the Sandia model's SAPM, each with its producer parameters.

    Catches: a design temperature computed with another cell model than the one the simulation runs.
    """
    inputs = ClearSkyDay.inputs()
    weather = inputs.weather_series
    poa_global = np.asarray(pv_calculation.calculate_irradiance(inputs, weather)[0]["poa_global"], dtype=float)

    np.testing.assert_allclose(
        pv_calculation.cell_temperature_in_celsius(inputs, weather, poa_global),
        pvlib.temperature.pvsyst_cell(poa_global, weather.temperature, weather.wind_speed, **pv_calculation.PVSYST_CELL_PARAMETERS),
    )
    sandia = SplitOfTheLoss.sandia(inputs)
    np.testing.assert_allclose(
        pv_calculation.cell_temperature_in_celsius(sandia, weather, poa_global),
        pvlib.temperature.sapm_cell(poa_global, weather.temperature, weather.wind_speed, **pv_calculation.SAPM_CELL_PARAMETERS),
    )


@pytest.mark.base
@pytest.mark.parametrize(
    "overrides",
    [
        {"inverter_database": PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE},
        {"inverter_database": PVLibModuleAndInverterEnum.ANTON_DRIESSE_INVERTER_DATABASE, "inverter_database_path": None},
        {"load_module_data": True},
    ],
)
def test_a_family_with_another_inverter_database_is_refused_naming_both_fields(overrides: Dict[str, Any]) -> None:
    """A family needs the bundled CEC inverter file; the message names both fields and their values.

    Before, the Sandia database died with a bare ``KeyError: 'Name'`` and the Anton Driesse one blamed
    ``load_module_data`` although it was false. The check runs before the zero-power shortcut too. Catches:
    a misconfigured family failing with a message that points at the wrong field.
    """
    inputs = dataclasses.replace(StringArray.inputs(10000.0), **overrides)

    with pytest.raises(ValueError, match="needs inverter_database CEC_INVERTER_DATABASE and load_module_data false"):
        pv_calculation.refuse_a_family_outside_the_bundled_cec_file(inputs)
    if not inputs.load_module_data:
        with pytest.raises(ValueError, match="this configuration has inverter_database"):
            pv_calculation.produce_pv_series(dataclasses.replace(inputs, array_peak_power_in_watt=0.0))


@pytest.mark.base
def test_a_named_string_inverter_row_is_refused_and_a_microinverter_row_passes() -> None:
    """A named row is a microinverter; one rated far above the module is refused with its numbers.

    The STP20000 row (20 000 W) behind the 435.16 W module would run at a few percent of its load in the
    per-module calculation and give 73 % efficiency; the Enphase IQ8P (475 W, 1.09 times the module) passes.
    Catches: a string inverter named as a row silently losing a quarter of the energy.
    """
    row = "SMA America: STP20000TL-US-10 [480V]"
    inputs = calculation_inputs(
        module_database_path=ClearSkyDay.inputs().module_database_path,
        inverter_database_path=ClearSkyDay.inputs().inverter_database_path,
        inverter_name=row,
        array_peak_power_in_watt=None,
    )
    module = pv_calculation.read_module(inputs)

    with pytest.raises(ValueError) as error:
        pv_calculation.produce_pv_series(inputs)
    message = str(error.value)
    assert row in message and "Paco 20000.0 W" in message and "435.16 W" in message and "microinverter" in message
    micro = dataclasses.replace(inputs, inverter_name=OLD_MICROINVERTER_NAME)
    pv_calculation.refuse_a_named_row_larger_than_a_microinverter(micro, module, pv_calculation.read_inverter(micro))


@pytest.mark.base
def test_the_cec_reader_refuses_a_missing_path_a_missing_row_and_a_duplicated_row(tmp_path: pathlib.Path) -> None:
    """The family's reader names what is wrong instead of guessing.

    Catches: a row count that passes with one row missing and another listed twice, and a missing file path
    blamed on the wrong field.
    """
    inputs = ClearSkyDay.inputs()
    columns = pv_calculation.StringInverterDesign.INVERTER_MODEL_COLUMNS
    with pytest.raises(KeyError, match="no path to it was given"):
        pv_calculation.cec_inverter_parameters(dataclasses.replace(inputs, inverter_database_path=None), ["a"], columns)
    with pytest.raises(KeyError, match=r"missing: \['No such inverter'\]"):
        pv_calculation.cec_inverter_parameters(inputs, [OLD_MICROINVERTER_NAME, "No such inverter"], columns)
    frame = pd.read_csv(inputs.inverter_database_path)
    duplicated = tmp_path / "duplicated.csv"
    pd.concat([frame, frame.loc[frame["Name"] == OLD_MICROINVERTER_NAME]]).to_csv(duplicated, index=False)
    with pytest.raises(KeyError, match="listed more than once: \\['Enphase"):
        pv_calculation.cec_inverter_parameters(dataclasses.replace(inputs, inverter_database_path=str(duplicated)), [OLD_MICROINVERTER_NAME], columns)


@pytest.mark.base
def test_a_blank_inverter_model_parameter_is_refused_by_row_and_column() -> None:
    """A blank model column would become NaN and then a year of 0 W AC; it is refused by name.

    Catches: ``errors="coerce"`` turning an empty ``C0`` into a silent zero output.
    """
    columns = pv_calculation.StringInverterDesign.INVERTER_MODEL_COLUMNS
    complete = {column: 1.0 for column in columns}
    pv_calculation.refuse_blank_inverter_parameters("row", complete, columns)

    with pytest.raises(ValueError, match=r"'row' has no finite value in \['C0', 'Pnt'\]"):
        pv_calculation.refuse_blank_inverter_parameters("row", {**complete, "C0": float("nan"), "Pnt": float("inf")}, columns)
    with pytest.raises(ValueError, match=r"\['Paco'\]"):
        pv_calculation.refuse_blank_inverter_parameters("row", {key: value for key, value in complete.items() if key != "Paco"}, columns)


@pytest.mark.base
def test_a_dc_ac_ratio_of_1_2_clips_at_the_inverters_rated_ac_power() -> None:
    """A 24 kWp array behind one 20 kW inverter is capped at Paco on the clear-sky day.

    pvlib still reports the maximum power point as the DC power, so the clipped energy is inverter
    loss. Catches: an AC power above the inverter's rating, or a DC/AC ratio of 1.2 that never clips.
    """
    array_peak_power_in_watt = 24000.0
    inputs = StringArray.inputs(array_peak_power_in_watt)
    layout = pv_calculation.string_array_layout(inputs, pv_calculation.read_module(inputs))
    frame = pv_calculation.produce_pv_series(inputs)
    ac_power_in_watt = frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy() * array_peak_power_in_watt
    dc_power_in_watt = frame[pv_calculation.PvSeriesColumn.DC_POWER_RATIO.value].to_numpy() * array_peak_power_in_watt
    rated_ac_power_in_watt = layout.number_of_inverters * float(layout.inverter["Paco"])

    assert layout.dc_ac_ratio == pytest.approx(1.2, abs=1e-9)
    assert (dc_power_in_watt > rated_ac_power_in_watt).any()
    assert ac_power_in_watt.max() == pytest.approx(rated_ac_power_in_watt)
    assert (ac_power_in_watt <= rated_ac_power_in_watt + 1e-9).all()


@pytest.mark.base
@pytest.mark.parametrize("array_peak_power_in_watt, standby_in_watt", [(2000.0, -5.39), (10000.0, -0.86), (22000.0, -1.79)])
def test_the_standby_draw_is_one_inverters_and_not_one_per_module(array_peak_power_in_watt: float, standby_in_watt: float) -> None:
    """At dawn the AC power is -Pnt per inverter, not one microinverter draw per module.

    A 2 kWp array has one 3 kW Sunny Boy (-5.39 W), a 10 kWp array one Symo 10.0-3 (-0.86 W), a 22 kWp array
    one 20 kW Sunny Tripower (-1.79 W); the 4.6, 23 or 51 modules of those arrays play no part. Catches: a standby
    draw multiplied by the number of modules, the microinverter behaviour surviving into the string model.
    """
    inputs = StringArray.inputs(array_peak_power_in_watt)
    layout = pv_calculation.string_array_layout(inputs, pv_calculation.read_module(inputs))
    frame = pv_calculation.produce_pv_series(inputs)
    ac_power_in_watt = frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy() * array_peak_power_in_watt

    assert ac_power_in_watt.min() == pytest.approx(-layout.number_of_inverters * float(layout.inverter["Pnt"]), abs=1e-9)
    assert ac_power_in_watt.min() == pytest.approx(standby_in_watt, abs=1e-9)


@pytest.mark.base
def test_the_clear_sky_yield_of_the_string_inverter_array_is_pinned() -> None:
    """The 10 kWp clear-sky day gives 71.8266 kWh AC and 74.3663 kWh DC behind one Fronius Symo 10.0-3.

    The Enphase IQ8P microinverters gave 72.3630 kWh AC on the same day (-0.74 % for the string inverter), the
    two Sunny Boy 5.0 of the first version of this change 71.8469 kWh; the DC power is the same in all three.
    The inverter loss is 3.42 % of DC. Catches: a string inverter that moves the yield by more than the CEC
    efficiencies predict, or that changes the modules' DC power.
    """
    inputs = StringArray.inputs(10000.0)
    frame = pv_calculation.produce_pv_series(inputs)
    ac_energy_in_kwh = StringArray.energy_in_kwh(
        frame, pv_calculation.PvSeriesColumn.AC_POWER_RATIO, 10000.0
    )
    dc_energy_in_kwh = StringArray.energy_in_kwh(
        frame, pv_calculation.PvSeriesColumn.DC_POWER_RATIO, 10000.0
    )

    assert ac_energy_in_kwh == pytest.approx(71.826619, abs=1e-4)
    assert dc_energy_in_kwh == pytest.approx(74.366321, abs=1e-4)
    assert 0.025 < (dc_energy_in_kwh - ac_energy_in_kwh) / dc_energy_in_kwh < 0.035


@pytest.mark.base
def test_without_an_inverter_a_family_sizes_nothing_and_needs_no_peak_power() -> None:
    """With ``integrate_inverter`` false no inverter is laid out, at any size, and AC equals DC.

    4 700 W lay in a refused band before; here it is never even sized. Catches: a layout derived, or refused,
    for an array whose inverter the configuration switched off.
    """
    inputs = dataclasses.replace(StringArray.inputs(4700.0), integrate_inverter=False, array_peak_power_in_watt=None)
    frame = pv_calculation.produce_pv_series(inputs)

    np.testing.assert_array_equal(
        frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy(),
        frame[pv_calculation.PvSeriesColumn.DC_POWER_RATIO.value].to_numpy(),
    )


@pytest.mark.base
def test_an_array_with_no_modules_needs_no_inverter_and_produces_no_power() -> None:
    """A zero-share rooftop array has no modules, no inverter and zero power in all three columns.

    A ``share_of_maximum_pv_potential`` of zero is a valid configuration, used by the RenoVisor
    baseline, the gas-house storage checks and the ``pv/array`` assembly's minimum sample. Catches:
    a string-inverter layout refusing to size an inverter for an empty array, or a NaN left in the
    frame by dividing by zero.
    """
    inputs = StringArray.inputs(0.0)
    frame = pv_calculation.produce_pv_series(inputs)

    assert list(frame.columns) == [column.value for column in pv_calculation.PvSeriesColumn]
    assert len(frame) == inputs.number_of_timesteps
    np.testing.assert_array_equal(frame.to_numpy(), np.zeros((inputs.number_of_timesteps, 3)))


@pytest.mark.base
def test_a_misspelt_module_fails_at_zero_power_as_at_any_other() -> None:
    """The names are checked before the zero-power shortcut.

    Catches: an unknown module name giving an all-zero frame for an empty array and a ``KeyError`` for a full
    one.
    """
    with pytest.raises(KeyError, match="No module No such module found"):
        pv_calculation.produce_pv_series(dataclasses.replace(StringArray.inputs(0.0), module_name="No such module"))

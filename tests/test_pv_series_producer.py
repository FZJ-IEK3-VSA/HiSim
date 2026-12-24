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
import pathlib
from types import ModuleType
from typing import Any, ClassVar, Dict

import numpy as np
import pytest

from hisim.caching import CacheKey, CanonicalJson, Fingerprints, ImportClosure, ProducerLayering
from hisim.components.generic_pv_system import calculation as pv_calculation
from hisim.components.generic_pv_system.calculation import (
    ARTIFACT_KIND,
    GenericInverter,
    PVLibModuleAndInverterEnum,
    PvSeriesInputs,
    PvWeatherSeries,
)
from hisim.components.weather import WeatherDataSourceEnum
from hisim.components.weather.calculation import WeatherSeriesInputs
from hisim.components.weather import calculation as weather_calculation
from tests.producer_probe import ProducerCopy

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


def _probe(directory: pathlib.Path, monkeypatch: pytest.MonkeyPatch, root: str, module: ModuleType) -> ProducerCopy:
    """Copy a real producer into an editable package under its own root.

    Args:
        directory: the directory to write the package into.
        monkeypatch: used to extend ``sys.path``.
        root: the package name the copy lives under; unique per test.
        module: the producer module to copy.

    Returns:
        ProducerCopy: the probe.
    """
    return ProducerCopy(directory, monkeypatch, root=root, modules={ProducerCopy.PRODUCER: module})


def _digest_with(probe: ProducerCopy, artifact_kind: str, dto: Any) -> str:
    """Return the key digest a DTO gets from the copied producer's code.

    Args:
        probe: the copied producer to fingerprint.
        artifact_kind: the artifact kind to key under.
        dto: the calculation's inputs. The DTO class is the real one; only the code the key is
            fingerprinted from comes from the copy.

    Returns:
        str: the digest.
    """
    closure = ImportClosure.of(probe.load(), root_package=probe.root)
    return CacheKey(
        artifact_kind=artifact_kind,
        code_fingerprint=Fingerprints.code(closure),
        # The copy's closure names ``hisim`` as an outside package, whose version is not what this
        # test is about; pin a constant for the third-party half, as the car-profile probe does.
        third_party_fingerprint="pinned by the test",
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
    """A baseline PV DTO for the default rooftop array without system losses, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        PvSeriesInputs: the DTO.
    """
    series = np.zeros(96)
    baseline: Dict[str, Any] = {
        "weather_artifact_key": "a" * 64,
        "module_database": PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE,
        "module_name": "Trina Solar TSM-435NE09RC.05",
        "inverter_database": PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE,
        "inverter_name": "Enphase Energy Inc : IQ8P-3P-72-E-DOM-US [208V]",
        "integrate_inverter": True,
        "load_module_data": False,
        "module_database_content_hash": "b" * 64,
        "inverter_database_content_hash": "c" * 64,
        "tilt_in_degrees": 30.0,
        "azimuth_in_degrees": 180.0,
        "system_loss_in_percent": 0.0,
        "number_of_timesteps": 96,
        "window_start": "2021-01-01T00:00:00",
        "module_database_path": "/home/somebody/HiSim/hisim/inputs/photovoltaic/cec_modules.csv",
        "inverter_database_path": "/home/somebody/HiSim/hisim/inputs/photovoltaic/cec_inverters.csv",
        "weather_series": PvWeatherSeries.of(
            dni_extra=series,
            dni=series,
            dhi=series,
            ghi=series,
            azimuth=series,
            apparent_zenith=series,
            temperature=series,
            wind_speed=series,
        ),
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
        "hisim",
        "hisim.caching",
        "hisim.caching.keys",
        "hisim.components",
        "hisim.components.generic_pv_system",
        "hisim.components.generic_pv_system.calculation",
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
    probe = _probe(tmp_path, monkeypatch, "pv_producer_probe", pv_calculation)
    before = probe.code_fingerprint()

    source = probe.source()
    edited = source.replace("ALBEDO: float = 0.2", "ALBEDO: float = 0.25")
    assert edited != source, "the line the edit targets has moved; point this test at another constant"
    probe.write(ProducerCopy.PRODUCER, edited)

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
    the way #628 changed it, and the resulting weather digest -- the prepared key the PV step
    puts into the PV DTO -- is followed into the PV key.

    Catches: a PV key that pins the weather by configuration rather than by artifact, which once
    let a corrected irradiance leave every downstream cache entry in place.
    """
    probe = _probe(tmp_path, monkeypatch, "weather_producer_probe_for_pv", weather_calculation)
    inputs = weather_inputs()
    weather_key_before = _digest_with(probe, weather_calculation.ARTIFACT_KIND, inputs)

    source = probe.source()
    edited = source.replace("zenith_tol_in_degrees: float = 87.0", "zenith_tol_in_degrees: float = 88.0")
    assert edited != source, "the line the edit targets has moved; point this test at another constant"
    probe.write(ProducerCopy.PRODUCER, edited)
    weather_key_after = _digest_with(probe, weather_calculation.ARTIFACT_KIND, inputs)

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
    assert digest_of(baseline) != digest_of(calculation_inputs(system_loss_in_percent=14.0))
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
    """The array's size, its price and its identity are not fields, and must not become fields.

    The produced series is a *ratio* -- AC power over peak power -- which the component multiplies by
    the configured power in ``i_simulate``, so two arrays of different size on the same roof share one
    entry. Cost, CO2 and identity fields never decide a physics result (spec §3.1).

    Catches: the whole ``PVSystemConfig`` being poured into the DTO, which is how the legacy key
    worked and why repricing a fuel used to invalidate a year of pvlib.
    """
    fields = {field.name for field in dataclasses.fields(PvSeriesInputs)}

    assert not fields & {
        "power_in_watt",
        "share_of_maximum_pv_potential",
        "source_weight",
        "location",
        "time",
        "predictive_control",
        "prediction_horizon",
        "component_id",
        "device_co2_footprint_in_kg",
        "investment_costs_in_euro",
        "lifetime_in_years",
        "maintenance_costs_in_euro_per_year",
        "subsidy_as_percentage_of_investment_costs",
    }
    material = CacheKey.for_producer(ARTIFACT_KIND, pv_calculation, calculation_inputs()).material
    for absent in ("power", "cost", "co2", "component_id"):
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
    def inputs(cls) -> PvSeriesInputs:
        """The rooftop array's inputs on 21 June 2021: the bundled CEC databases, the generic PVWatts inverter, no system loss, clear sky.

        Returns:
            PvSeriesInputs: the DTO, its weather computed by pvlib's clear-sky model.
        """
        import pandas as pd  # pylint: disable=import-outside-toplevel
        import pvlib  # pylint: disable=import-outside-toplevel

        from hisim import utils  # pylint: disable=import-outside-toplevel

        times = pd.date_range("2021-06-21", periods=96, freq="900s", tz="Europe/Berlin")
        location = pvlib.location.Location(cls.LATITUDE_IN_DEGREES, cls.LONGITUDE_IN_DEGREES)
        position = location.get_solarposition(times)
        clear_sky = location.get_clearsky(times)
        paths = utils.HISIMPATH["photovoltaic"]
        return calculation_inputs(
            inverter_name=GenericInverter.PVWATTS.value,
            module_database_path=str(paths["cec_modules"]),
            inverter_database_path=str(paths["cec_inverters"]),
            window_start="2021-06-21T00:00:00",
            weather_series=PvWeatherSeries.of(
                dni_extra=pvlib.irradiance.get_extra_radiation(times).to_numpy(),
                dni=clear_sky["dni"].to_numpy(),
                dhi=clear_sky["dhi"].to_numpy(),
                ghi=clear_sky["ghi"].to_numpy(),
                azimuth=position["azimuth"].to_numpy(),
                apparent_zenith=position["apparent_zenith"].to_numpy(),
                temperature=np.full(96, 20.0),
                wind_speed=np.full(96, 2.0),
            ),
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
    ac_ratio = frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy()
    solar = frame[pv_calculation.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value].to_numpy()

    irradiance = pv_calculation.calculate_irradiance(inputs, inputs.weather_series)
    np.testing.assert_array_equal(
        ac_ratio, pv_calculation.simulate_cec(inputs, inputs.weather_series, module, None, irradiance).ac_power_ratios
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

    The module loss (sun minus DC) and the inverter loss (DC minus AC) are therefore never negative, and the generic
    PVWatts inverter has no standby draw, so the AC power is never below 0. Catches: a DC column taken after the
    inverter and a DC power that is NaN at night.
    """
    inputs = ClearSkyDay.inputs() if model == "cec" else SplitOfTheLoss.sandia(ClearSkyDay.inputs())
    columns = SplitOfTheLoss.columns(inputs)
    ac_ratio, dc_ratio, solar = columns["AC_POWER_RATIO"], columns["DC_POWER_RATIO"], columns["SOLAR_POWER_ON_MODULES_RATIO"]

    assert not np.isnan(dc_ratio).any()
    assert (dc_ratio >= 0.0).all()
    assert (solar >= dc_ratio).all()
    assert (dc_ratio >= ac_ratio).all()
    assert ac_ratio.min() == 0.0
    noon = int(np.argmax(solar))
    assert 0.95 < ac_ratio[noon] / dc_ratio[noon] < 1.0


@pytest.mark.base
@pytest.mark.parametrize("model", ["cec", "sandia"])
def test_without_an_inverter_the_dc_power_is_the_ac_power(model: str) -> None:
    """With ``integrate_inverter`` false the DC column equals the AC column, so the inverter loses nothing.

    Catches: a DC power that differs from the AC power when no inverter is simulated, which would book an inverter
    loss for an array without one.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), integrate_inverter=False)
    if model == "sandia":
        inputs = SplitOfTheLoss.sandia(inputs)
    columns = SplitOfTheLoss.columns(inputs)
    np.testing.assert_array_equal(columns["DC_POWER_RATIO"], columns["AC_POWER_RATIO"])
    assert columns["DC_POWER_RATIO"].max() > 0.5


@pytest.mark.base
def test_the_dc_and_ac_power_ratios_follow_the_inverter_model_and_are_nan_free() -> None:
    """``dc_and_ac_power_ratios`` divides by the peak power, runs pvlib's Sandia inverter, and maps NaN to 0.

    380 W DC at 40 V into a named Enphase IQ8P row give 0.873 DC and 0.850 AC per watt peak of a 435.16 W module; 1 W
    DC is below the inverter's start-up power of 1.87 W, so the AC power is its standby draw of -0.045 W; NaN (a
    night step) gives 0.0 in both. Without the inverter the AC ratio is a copy of the DC ratio. Catches: a ratio
    divided by something else than the module's peak power, and a NaN left in either column.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), inverter_name=PvWattsHand.MICROINVERTER_ROW)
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


@pytest.mark.base
def test_the_system_loss_comes_off_the_dc_power_before_the_inverter_limits_it() -> None:
    """At a loss of 14 % each inverter receives 86 % of the module's DC power and delivers up to its full rating.

    The generic inverter is rated at 1 / 1.1 W AC per watt peak and takes in at most 0.93914 W DC. A module at 1.2 W per
    watt peak leaves it 1.032 W, so it delivers its whole rating; one at 1.0 W leaves it 0.86 W, which is below the
    limit and gives 0.86 times 0.96883 W. The named 475 W microinverter behind a module of 700 W gives 475 W; behind one
    of 300 W it receives 258 W and gives 252 W. Catches: a loss taken off the AC power, which would leave 86 % of the
    rating, or a named inverter that receives the power before the loss.
    """
    generic = dataclasses.replace(ClearSkyDay.inputs(), system_loss_in_percent=14.0)
    power_in_watt = np.array([1.2, 1.0, np.nan])
    ratios = pv_calculation.dc_and_ac_power_ratios(generic, None, np.full(3, 40.0), power_in_watt, 1.0)
    np.testing.assert_allclose(ratios.dc_power_ratios, [1.032, 0.86, 0.0], rtol=1e-12)
    np.testing.assert_allclose(ratios.ac_power_ratios, [1.0 / 1.1, 0.833190, 0.0], rtol=1e-6)

    named = dataclasses.replace(generic, inverter_name=PvWattsHand.MICROINVERTER_ROW)
    inverter = pv_calculation.read_inverter(named)
    limited = pv_calculation.dc_and_ac_power_ratios(named, inverter, np.array([40.0]), np.array([700.0]), 435.16)
    np.testing.assert_allclose(limited.dc_power_ratios, [0.86 * 700.0 / 435.16], rtol=1e-12)
    np.testing.assert_allclose(limited.ac_power_ratios, [inverter["Paco"] / 435.16], rtol=1e-12)
    below_the_rating = pv_calculation.dc_and_ac_power_ratios(named, inverter, np.array([40.0]), np.array([300.0]), 435.16)
    np.testing.assert_allclose(below_the_rating.ac_power_ratios * 435.16, [252.07], rtol=1e-4)


class PvWattsHand:
    """Hand numbers of the generic PVWatts V5 inverter and the database rows its tests compare with.

    Per watt peak of the array the inverter's AC rating is Pac0 = 1 / 1.1 = 0.90909 and its DC input limit
    Pdc0 = Pac0 / 0.968 = 0.93914, so the load fraction is ζ = DC × 1.0648. The efficiency is
    η = 0.968 / 0.9637 · (-0.0162 ζ - 0.0059 / ζ + 0.9858) (Dobos 2014, Eqn. 10). For example, a DC power of
    0.5 W per watt peak is ζ = 0.5324, η = 1.004462 · (0.9858 - 0.008625 - 0.011082) = 0.970404, 0.485202 W AC.
    """

    #: DC power per watt peak, and the AC power per watt peak computed by hand from Eqn. 10.
    DC_POWER_RATIOS: ClassVar[tuple] = (0.1, 0.25, 0.5, 0.75)
    AC_POWER_RATIOS: ClassVar[tuple] = (0.0932809, 0.2409011, 0.4852020, 0.7273370)

    #: A microinverter row (475 W) and a string-inverter row (20 000 W) of the bundled CEC inverter file.
    MICROINVERTER_ROW: ClassVar[str] = "Enphase Energy Inc : IQ8P-3P-72-E-DOM-US [208V]"
    STRING_INVERTER_ROW: ClassVar[str] = "SMA America: STP20000TL-US-10 [480V]"


@pytest.mark.base
def test_the_pvwatts_parameters_are_the_manuals_and_pvlibs_defaults() -> None:
    """ηref 0.9637 and the DC/AC ratio 1.1 are the PVWatts V5 manual's defaults, ηref also pvlib's; ηnom is 0.968.

    Catches: a parameter edited away from its cited source, or pvlib changing its default ηref under the citation.
    """
    import inspect  # pylint: disable=import-outside-toplevel

    import pvlib  # pylint: disable=import-outside-toplevel

    parameters = inspect.signature(pvlib.inverter.pvwatts).parameters
    assert pv_calculation.PvWattsInverter.NOMINAL_EFFICIENCY == 0.968
    assert pv_calculation.PvWattsInverter.REFERENCE_EFFICIENCY == 0.9637 == parameters["eta_inv_ref"].default
    assert pv_calculation.PvWattsInverter.DC_AC_RATIO == 1.1
    assert pv_calculation.PvWattsInverter.rated_ac_power_in_watt(4000.0) == pytest.approx(3636.36, abs=0.005)


@pytest.mark.base
def test_the_nominal_efficiency_is_the_median_of_the_bundled_household_cec_inverters() -> None:
    """ηnom is the median of Paco / Pdco over the bundled CEC rows with 3 kW <= Paco <= 30 kW, to 3 decimals.

    The 936 rows give 0.96798, so 0.968. Catches: the constant drifting from the statistic its docstring states,
    and an edited inverter file that moves the household median without anyone deciding the new value.
    """
    import pandas as pd  # pylint: disable=import-outside-toplevel

    from hisim import utils  # pylint: disable=import-outside-toplevel

    inverters = pd.read_csv(utils.HISIMPATH["photovoltaic"]["cec_inverters"])
    rated_ac_in_watt = pd.to_numeric(inverters["Paco"], errors="coerce")
    rated_dc_in_watt = pd.to_numeric(inverters["Pdco"], errors="coerce")
    household = (rated_ac_in_watt >= 3000.0) & (rated_ac_in_watt <= 30000.0)
    efficiencies = (rated_ac_in_watt[household] / rated_dc_in_watt[household]).dropna()
    assert len(efficiencies) == 936
    assert round(float(efficiencies.median()), 3) == pv_calculation.PvWattsInverter.NOMINAL_EFFICIENCY


@pytest.mark.base
def test_the_pvwatts_efficiency_at_part_load_is_the_hand_computed_curve() -> None:
    """At 0.1, 0.25, 0.5 and 0.75 W DC per watt peak the AC power is the hand-computed η times the DC power.

    The efficiency rises from 0.9328 at ζ = 0.106 to 0.9704 at ζ = 0.532 and falls slightly to 0.9698 at ζ = 0.799.
    Catches: the inverter sized at Pdc0 = Pac0 (no division by ηnom), the DC/AC ratio applied the wrong way round,
    and ηref swapped with ηnom.
    """
    ac = pv_calculation.pvwatts_ac_power_ratios(np.array(PvWattsHand.DC_POWER_RATIOS))
    np.testing.assert_allclose(ac, PvWattsHand.AC_POWER_RATIOS, rtol=0.0, atol=1e-7)


@pytest.mark.base
def test_the_pvwatts_inverter_clips_at_its_rating_and_gives_nothing_at_night() -> None:
    """Above Pdc0 the AC power is Pac0 = 1 / 1.1 per watt peak; zero DC and a DC below 0.6 % of Pdc0 give 0 W.

    0.95 W DC per watt peak is ζ = 1.012, just above the input limit, so it is clipped like 1.0 and 1.2 W. At 0.003 W
    (ζ = 0.0032) the curve's efficiency is negative and pvlib clamps the AC power to 0: no standby draw, no AC power
    below 0. Catches: clipping at the DC peak power instead of the AC rating, and a night-time consumption.
    """
    ac = pv_calculation.pvwatts_ac_power_ratios(np.array([0.95, 1.0, 1.2, 0.0, 0.003]))
    pac0 = 1.0 / pv_calculation.PvWattsInverter.DC_AC_RATIO
    np.testing.assert_allclose(ac, [pac0, pac0, pac0, 0.0, 0.0], rtol=1e-12, atol=0.0)


@pytest.mark.base
def test_doubling_the_array_doubles_the_pvwatts_ac_power() -> None:
    """In watts, twice the DC power through an inverter twice as large gives twice the AC power, clipped or not.

    The inverter is sized from the array (Pdc0 = P / 1.1 / 0.968), so the model is homogeneous and the per-watt-peak
    ratio the producer stores is exact for every array size; that is why the peak power is no key material.
    Catches: an inverter of fixed size, whose part-load efficiency would make the yield per kWp depend on the array.
    """
    import pvlib  # pylint: disable=import-outside-toplevel

    dc_ratios = np.array([0.0, 0.003, 0.1, 0.5, 0.9, 1.2])
    dc_ac_ratio = pv_calculation.PvWattsInverter.DC_AC_RATIO
    eta_nom = pv_calculation.PvWattsInverter.NOMINAL_EFFICIENCY
    for peak_power_in_watt in (1000.0, 4747.2, 10000.0, 22272.28):
        dc_input_limit_in_watt = peak_power_in_watt / dc_ac_ratio / eta_nom
        once = pvlib.inverter.pvwatts(dc_ratios * peak_power_in_watt, dc_input_limit_in_watt, eta_inv_nom=eta_nom)
        twice = pvlib.inverter.pvwatts(2 * dc_ratios * peak_power_in_watt, 2 * dc_input_limit_in_watt, eta_inv_nom=eta_nom)
        np.testing.assert_allclose(twice, 2 * once, rtol=1e-12, atol=1e-9)
        np.testing.assert_allclose(once, pv_calculation.pvwatts_ac_power_ratios(dc_ratios) * peak_power_in_watt, rtol=1e-12, atol=1e-9)


@pytest.mark.base
def test_the_clear_sky_yield_per_kwp_does_not_step_with_the_array_size() -> None:
    """Every array from 1 to 30 kWp in 5 W steps yields the same AC energy per kWp on the clear-sky day, within 1e-9.

    Computed in watts with pvlib's PVWatts inverter sized from each array, not with the stored ratio, so a step
    would show. A catalogue of real inverters moved the yield per kWp by up to about 1 % between neighbouring sizes.
    Catches: any size-dependent inverter choice or rating creeping back into the rooftop preset.
    """
    import pvlib  # pylint: disable=import-outside-toplevel

    frame = pv_calculation.produce_pv_series(ClearSkyDay.inputs())
    dc_ratios = frame[pv_calculation.PvSeriesColumn.DC_POWER_RATIO.value].to_numpy()
    sizes_in_watt = np.arange(1000.0, 30000.0 + 1.0, 5.0)
    dc_ac_ratio = pv_calculation.PvWattsInverter.DC_AC_RATIO
    eta_nom = pv_calculation.PvWattsInverter.NOMINAL_EFFICIENCY
    ac_in_watt = pvlib.inverter.pvwatts(
        np.outer(sizes_in_watt, dc_ratios), (sizes_in_watt / dc_ac_ratio / eta_nom)[:, None], eta_inv_nom=eta_nom
    )
    yield_per_kwp = ac_in_watt.sum(axis=1) * 0.25 / sizes_in_watt
    assert yield_per_kwp[0] == pytest.approx(7.187242, abs=1e-6)
    assert np.abs(np.diff(yield_per_kwp)).max() / yield_per_kwp[0] < 1e-9


@pytest.mark.base
def test_the_rooftop_array_runs_its_dc_power_through_pvwatts_and_reads_no_inverter_row() -> None:
    """The AC column is the PVWatts curve of the DC column, even with no inverter database to read.

    The 10 kWp clear-sky day gives 74.3663 kWh DC and 71.8724 kWh AC (one named IQ8P per module: 72.3630 kWh).
    Catches: the generic inverter looked up as a database row, and an AC column computed from something else than
    the array's DC power.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), inverter_database_path=None, inverter_database_content_hash=None)
    frame = pv_calculation.produce_pv_series(inputs)
    dc = frame[pv_calculation.PvSeriesColumn.DC_POWER_RATIO.value].to_numpy()
    ac = frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].to_numpy()
    np.testing.assert_array_equal(ac, pv_calculation.pvwatts_ac_power_ratios(dc))
    assert dc.sum() * 10 * 0.25 == pytest.approx(74.3663, abs=5e-5)
    assert ac.sum() * 10 * 0.25 == pytest.approx(71.8724, abs=5e-5)


@pytest.mark.base
def test_a_named_string_inverter_row_is_refused_and_a_microinverter_row_passes() -> None:
    """A named row above twice the module's peak power is refused with its Paco; the IQ8P at 1.09 times passes.

    Catches: a string inverter run on the per-module path, where it would work at 2 % of its load, and a refusal
    of the microinverters the per-module path exists for.
    """
    inputs = ClearSkyDay.inputs()
    with pytest.raises(ValueError, match="Paco 20000.0 W, more than 2 times the 435.16 W"):
        pv_calculation.produce_pv_series(dataclasses.replace(inputs, inverter_name=PvWattsHand.STRING_INVERTER_ROW))
    frame = pv_calculation.produce_pv_series(dataclasses.replace(inputs, inverter_name=PvWattsHand.MICROINVERTER_ROW))
    assert frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value].sum() * 10 * 0.25 == pytest.approx(72.3630, abs=5e-5)


@pytest.mark.base
def test_without_an_inverter_no_row_is_read() -> None:
    """``integrate_inverter`` false reads no inverter row, so a missing database or a misspelt row does not matter.

    Catches: an inverter row read, and refused, for an array whose inverter is not simulated.
    """
    inputs = dataclasses.replace(
        ClearSkyDay.inputs(),
        integrate_inverter=False,
        inverter_name="no such inverter",
        inverter_database_path=None,
        inverter_database_content_hash=None,
    )
    frame = pv_calculation.produce_pv_series(inputs)
    np.testing.assert_array_equal(
        frame[pv_calculation.PvSeriesColumn.AC_POWER_RATIO.value], frame[pv_calculation.PvSeriesColumn.DC_POWER_RATIO.value]
    )


@pytest.mark.base
def test_a_misspelt_or_blank_inverter_row_is_refused_by_name(tmp_path: pathlib.Path) -> None:
    """A row that is not in the file is a KeyError, and a row with a blank model column a ValueError naming it.

    Catches: a missing row read as an empty frame, and a blank ``Pnt`` that would become a year of 0 W AC.
    """
    inputs = dataclasses.replace(ClearSkyDay.inputs(), inverter_name="no such inverter")
    with pytest.raises(KeyError, match="0 times"):
        pv_calculation.read_inverter(inputs)

    blank_csv = tmp_path / "blank_pnt.csv"
    blank_csv.write_text(
        "Name,Paco,Pdco,Vdco,Pso,C0,C1,C2,C3,Pnt\n"
        "BlankPntRow,400.0,420.0,40.0,5.0,0.0,0.0,0.0,0.0,\n",
        encoding="utf-8",
    )
    blank_inputs = dataclasses.replace(
        ClearSkyDay.inputs(),
        inverter_name="BlankPntRow",
        inverter_database=PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE,
        inverter_database_path=str(blank_csv),
    )
    with pytest.raises(ValueError, match=r"\['Pnt'\]"):
        pv_calculation.read_inverter(blank_inputs)

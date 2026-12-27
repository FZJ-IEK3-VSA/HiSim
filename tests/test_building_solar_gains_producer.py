"""Tests for the building's solar-gains producer: its layering, its fingerprint and its chain to the weather.

The gains through the windows are the third artifact keyed under ``roadmap/cache_service_spec.md`` §3,
and the first one that is *chained*: it is computed from the weather series, which have a key of their
own. These tests pin the three promises that makes. The producer's import closure stays small and free
of component machinery, so hashing all of it is affordable -- and it contains the window optics, so an
edit to them moves the key by itself. The weather enters the key as a reference and not as data: a
different weather artifact key is a different entry, while the series themselves are payload and never
touch the key. And the window geometry is key material, so two buildings with different windows cannot
share a series.
"""

import math
import pathlib
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pytest

from hisim.caching import CacheKey, ImportClosure, ProducerLayering
from hisim.components.building import solar_gains, window
from hisim.components.building.solar_gains import ARTIFACT_KIND, OpaqueSurfaceGeometry, SeriesColumn, SolarGainsInputs, WindowGeometry, produce_solar_gains
from hisim.components.building.window import Window
from tests.producer_probe import ProducerCopy

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


ROOT = "solar_gains_probe"
WINDOW = "window"
REAL_WINDOW_IMPORT = "from hisim.components.building.window import Window"


def _probe(directory: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> ProducerCopy:
    """Copy the real producer and window optics into an editable package.

    The producer's import of the window module is rewritten to the copy, so that editing the optics
    is an edit inside the closure, exactly as it is in the package.

    Args:
        directory: the directory to write the package into.
        monkeypatch: used to extend ``sys.path``.

    Returns:
        ProducerCopy: the probe.
    """
    return ProducerCopy(
        directory,
        monkeypatch,
        root=ROOT,
        modules={WINDOW: window, ProducerCopy.PRODUCER: solar_gains},
        rewrites={ProducerCopy.PRODUCER: {REAL_WINDOW_IMPORT: f"from {ROOT}.{WINDOW} import Window"}},
    )


def window_geometry(**overrides: Any) -> WindowGeometry:
    """A south-facing window of the default TABULA house, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        WindowGeometry: the window.
    """
    baseline: Dict[str, Any] = {
        "tilt_angle_in_degrees": 90.0,
        "azimuth_angle_in_degrees": 180.0,
        "area_in_m2": 6.5,
        "frame_area_fraction_reduction_factor": 0.3,
        "glass_solar_transmittance": 0.6,
        "nonperpendicular_reduction_factor": 0.9,
        "external_shading_vertical_reduction_factor": 0.6,
    }
    baseline.update(overrides)
    return WindowGeometry(**baseline)


def opaque_surface(**overrides: Any) -> OpaqueSurfaceGeometry:
    """A south wall quarter of the default TABULA house, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        OpaqueSurfaceGeometry: the surface.
    """
    baseline: Dict[str, Any] = {"tilt_angle_in_degrees": 90.0, "azimuth_angle_in_degrees": 180.0, "shaded_collecting_area_in_m2": 0.12}
    baseline.update(overrides)
    return OpaqueSurfaceGeometry(**baseline)


def daylight_series(value: float) -> np.ndarray:
    """Two timesteps of one constant, so a DTO can be built without a weather file.

    Args:
        value: the value both timesteps carry.

    Returns:
        np.ndarray: the series.
    """
    return np.array([value, value])


def calculation_inputs(**overrides: Any) -> SolarGainsInputs:
    """A baseline DTO for two timesteps of one south-facing window and wall, with any field replaced.

    Args:
        **overrides: fields to change from the baseline.

    Returns:
        SolarGainsInputs: the DTO.
    """
    baseline: Dict[str, Any] = {
        "weather_artifact_key": "a" * 64,
        "year": 2021,
        "seconds_per_timestep": 900,
        "timesteps": 2,
        "window_start": "2021-01-01T00:00:00",
        "windows": (window_geometry(),),
        "opaque_surfaces": (opaque_surface(),),
        "azimuth_in_degrees": daylight_series(180.0),
        "direct_normal_irradiance_in_watt_per_square_meter": daylight_series(620.0),
        "diffuse_horizontal_irradiance_in_watt_per_square_meter": daylight_series(145.0),
        "global_horizontal_irradiance_in_watt_per_square_meter": daylight_series(480.0),
        "direct_normal_irradiance_extra_in_watt_per_square_meter": daylight_series(1361.0),
        "apparent_zenith_in_degrees": daylight_series(40.0),
    }
    baseline.update(overrides)
    return SolarGainsInputs(**baseline)


def digest_of(inputs: SolarGainsInputs) -> str:
    """The cache key digest the Building would look the gains series up under.

    Args:
        inputs: the calculation's inputs.

    Returns:
        str: the digest.
    """
    return CacheKey.for_producer(ARTIFACT_KIND, solar_gains, inputs).digest


@pytest.mark.base
def test_the_producer_obeys_the_layering_rule() -> None:
    """The producer imports nothing from the component or simulator machinery, and little else.

    This is the lint the whole scheme rests on (spec §3): the fingerprint hashes 100% of the closure,
    which is only affordable because the closure is tiny. It is asserted as an exact set rather than a
    mere absence of violations, so that an import which quietly drags a frequently edited module into
    the closure -- and would therefore throw every cached gains series away on every edit to it -- has
    to be justified here. ``hisim.components.building.window`` is in it on purpose: the optics are the
    calculation; they import nothing further from HiSim. ``envelope.py`` is not: it imports the building description
    and with it the building package, so the surfaces arrive as numbers.

    Catches: a producer reaching for ``Component``, ``BuildingModelParameters`` or ``loadtypes``, which
    would make it uncallable without a simulator and its key hostage to unrelated edits.
    """
    closure = ImportClosure.of(solar_gains)

    ProducerLayering.check(closure)
    assert not ProducerLayering.violations(closure)
    assert set(closure.package_modules) == {
        "hisim",
        "hisim.caching",
        "hisim.caching.keys",
        "hisim.components",
        "hisim.components.building",
        "hisim.components.building.solar_gains",
        "hisim.components.building.window",
    }, (
        "every HiSim module in the closure is hashed into the gains' cache key, so adding one means its "
        "edits invalidate every cached gains series; pass plain values through the DTO instead"
    )
    assert set(closure.third_party_top_levels) == {"numpy", "pandas", "pvlib"}
    assert not closure.dynamic_import_sites


@pytest.mark.base
def test_an_edit_to_the_producer_changes_its_code_fingerprint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One changed line in the producer's own source is a different fingerprint, with no bump anywhere.

    Catches: a fingerprint that hashes anything other than the producer's current source -- a module
    name, an mtime, a stale ``__pycache__`` -- which would serve gains computed by the previous version
    of the calculation, the #628 failure one component further down.
    """
    probe = _probe(tmp_path, monkeypatch)
    before = probe.code_fingerprint()

    source = probe.source(ProducerCopy.PRODUCER)
    edited = source.replace(
        "(direct_normal != 0) | (diffuse_horizontal != 0)",
        "(direct_normal > 0) | (diffuse_horizontal != 0)",
    )
    assert edited != source, "the line the edit targets has moved; point this test at another line"
    probe.write(ProducerCopy.PRODUCER, edited)

    assert probe.code_fingerprint() != before


@pytest.mark.base
def test_an_edit_to_the_window_optics_changes_the_fingerprint(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The optics are part of the calculation, so editing them moves the key of every gains series.

    The window model is a module of its own and is imported rather than inlined, which is only safe
    because the closure follows the import. If it ever stopped following it, a change to the angle of
    incidence or to the reduction factors would be served from entries computed before it.

    Catches: the closure being narrowed to the producer's own file.
    """
    probe = _probe(tmp_path, monkeypatch)
    before = probe.code_fingerprint()

    source = probe.source(WINDOW)
    edited = source.replace(
        "return (1 + math.cos(self.window_tilt_angle_rad)) / 2",
        "return (1 + math.cos(self.window_tilt_angle_rad)) / 2.0",
    )
    assert edited != source, "the line the edit targets has moved; point this test at another line"
    probe.write(WINDOW, edited)

    assert probe.code_fingerprint() != before


@pytest.mark.base
def test_an_edit_outside_the_closure_leaves_the_fingerprint_alone(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A module the producer does not import cannot invalidate its artifacts.

    The other half of the promise: if every edit anywhere invalidated the cache, the scheme would be
    commit-keying under another name and nobody would ever get a hit.

    Catches: a fingerprint widened to the package, the repository or the commit.
    """
    probe = _probe(tmp_path, monkeypatch)
    probe.write("stranger", '"""A module nothing imports."""\n\nVALUE = 1\n')
    before = probe.code_fingerprint()

    probe.write("stranger", '"""A module nothing imports."""\n\nVALUE = 2\n')

    assert probe.code_fingerprint() == before


@pytest.mark.base
def test_the_weather_enters_the_key_as_a_reference_and_not_as_data() -> None:
    """The upstream artifact key moves this key; the series it stands for never touch it.

    This is the Merkle composition of spec §3.1. The weather's own digest already stands for its data
    file, its station, its year, its timestep and its producer's code, so naming it is enough -- and
    hashing the series instead would mean hashing half a million floats on every lookup for no
    additional promise.

    Catches: the chain being cut (an edited weather file served with gains computed from the old one)
    and the payload fields leaking into the key material (a key that changes for no reason and never
    hits).
    """
    baseline = calculation_inputs()
    other_weather = calculation_inputs(weather_artifact_key="b" * 64)
    other_series = calculation_inputs(
        azimuth_in_degrees=daylight_series(90.0),
        direct_normal_irradiance_in_watt_per_square_meter=daylight_series(10.0),
        diffuse_horizontal_irradiance_in_watt_per_square_meter=daylight_series(11.0),
        global_horizontal_irradiance_in_watt_per_square_meter=daylight_series(12.0),
        direct_normal_irradiance_extra_in_watt_per_square_meter=daylight_series(13.0),
        apparent_zenith_in_degrees=daylight_series(14.0),
    )

    assert digest_of(baseline) != digest_of(other_weather)
    assert digest_of(baseline) == digest_of(other_series)
    assert "620.0" not in CacheKey.for_producer(ARTIFACT_KIND, solar_gains, baseline).material


@pytest.mark.base
def test_what_changes_the_series_changes_the_key() -> None:
    """Every window number, every span field and the run's start are key material.

    A refurbishment that changes the glazing, a building scaled to another floor area, a roof light
    instead of a facade window: all of them compute a different series and must therefore be filed
    under a different key.

    Catches: a field that decides the result being left out of the DTO -- two different series under
    one key, which is the one failure a shared cache cannot recover from.
    """
    baseline = calculation_inputs()

    assert digest_of(baseline) != digest_of(calculation_inputs(timesteps=3))
    assert digest_of(baseline) != digest_of(calculation_inputs(seconds_per_timestep=3600))
    assert digest_of(baseline) != digest_of(calculation_inputs(year=2022))
    # A July window reads other weather values than a January window under the same weather artifact
    # key, which names the weather's whole year.
    assert digest_of(baseline) != digest_of(calculation_inputs(window_start="2021-07-01T00:00:00"))
    for field_name, changed_value in (
        ("tilt_angle_in_degrees", 0.0),
        ("azimuth_angle_in_degrees", None),
        ("area_in_m2", 7.0),
        ("frame_area_fraction_reduction_factor", 0.25),
        ("glass_solar_transmittance", 0.55),
        ("nonperpendicular_reduction_factor", 0.85),
        ("external_shading_vertical_reduction_factor", 0.7),
    ):
        changed = calculation_inputs(windows=(window_geometry(**{field_name: changed_value}),))
        assert digest_of(baseline) != digest_of(changed), f"{field_name} does not reach the key"
    assert digest_of(baseline) != digest_of(calculation_inputs(windows=(window_geometry(), window_geometry())))
    for field_name, changed_value in (
        ("tilt_angle_in_degrees", 45.0),
        ("azimuth_angle_in_degrees", 90.0),
        ("shaded_collecting_area_in_m2", 0.13),
    ):
        changed = calculation_inputs(opaque_surfaces=(opaque_surface(**{field_name: changed_value}),))
        assert digest_of(baseline) != digest_of(changed), f"{field_name} of a surface does not reach the key"
    assert digest_of(baseline) != digest_of(calculation_inputs(opaque_surfaces=()))


@pytest.mark.base
def test_the_produced_series_has_one_value_per_timestep_and_is_dark_at_night() -> None:
    """The series covers the simulated span, and a timestep with no irradiance at all carries no gain.

    The optics only see the timesteps with irradiance: the sun's position at night may be missing.

    Catches: an off-by-one in the produced length, and a gain or a refusal at night.
    """
    inputs = calculation_inputs(
        timesteps=3,
        azimuth_in_degrees=np.array([180.0, 180.0, 180.0]),
        direct_normal_irradiance_in_watt_per_square_meter=np.array([620.0, 0.0, 620.0]),
        diffuse_horizontal_irradiance_in_watt_per_square_meter=np.array([145.0, 0.0, 145.0]),
        global_horizontal_irradiance_in_watt_per_square_meter=np.array([480.0, 0.0, 480.0]),
        direct_normal_irradiance_extra_in_watt_per_square_meter=np.array([1361.0, 0.0, 1361.0]),
        apparent_zenith_in_degrees=np.array([40.0, math.nan, 40.0]),
    )

    produced = produce_solar_gains(inputs)

    assert list(produced.columns) == ["solar_gain_through_windows", "solar_gain_through_opaque_elements"]
    for column in SeriesColumn:
        gains = produced[column].tolist()
        assert len(gains) == 3
        assert gains[1] == 0.0
        assert gains[0] > 0.0
        assert gains[0] == gains[2]


@pytest.mark.base
@pytest.mark.parametrize("gap", ["direct_normal", "diffuse_horizontal", "global_horizontal"])
def test_a_gap_in_the_weather_is_refused_and_not_taken_for_night(gap: str) -> None:
    """A timestep whose only irradiance is not a number counts as daylight, so the producer refuses it.

    Catches: a test for daylight, such as ``> 0``, that takes a missing number for darkness and gives the house no sun.
    """
    dark: Dict[str, Any] = {
        f"{name}_irradiance_in_watt_per_square_meter": np.array([0.0]) for name in ("direct_normal", "diffuse_horizontal", "global_horizontal")
    }
    dark[f"{gap}_irradiance_in_watt_per_square_meter"] = np.array([math.nan])
    with pytest.raises(ValueError, match="not a finite number in 1 timesteps with daylight"):
        produce_solar_gains(calculation_inputs(timesteps=1, **dark))


class CountingIrradiance:
    """A stand-in for the plane irradiance that counts its calls and returns a fixed value per plane."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.planes: List[Tuple[float, Optional[float]]] = []

    def __call__(self, tilt_angle_in_degrees: float, azimuth_angle_in_degrees: Optional[float], **weather: np.ndarray) -> np.ndarray:
        """Record the plane and return 100 W/m² on a vertical, 200 W/m² on any other plane."""
        self.planes.append((tilt_angle_in_degrees, azimuth_angle_in_degrees))
        return np.full(len(weather["sun_azimuth_in_degrees"]), 100.0 if tilt_angle_in_degrees == 90.0 else 200.0)


@pytest.mark.base
def test_a_surface_on_a_windows_plane_uses_the_windows_irradiance(monkeypatch: pytest.MonkeyPatch) -> None:
    """The irradiance is evaluated once per plane, and every window and surface on it multiplies it.

    Catches: one evaluation per surface of a house whose walls lie on its window planes, and a surface summed with
    another plane's irradiance.
    """
    counting = CountingIrradiance()
    monkeypatch.setattr(Window, "irradiance_on_plane_in_watt_per_m2", staticmethod(counting))
    roof = opaque_surface(tilt_angle_in_degrees=45.0, shaded_collecting_area_in_m2=0.3)
    inputs = calculation_inputs(timesteps=1, opaque_surfaces=(opaque_surface(), roof))

    produced = produce_solar_gains(inputs)

    assert counting.planes == [(90.0, 180.0), (45.0, 180.0)]
    assert produced[SeriesColumn.THROUGH_WINDOWS].tolist() == [pytest.approx(100.0 * 0.6 * 0.9 * 0.6 * (1.0 - 0.3) * 6.5)]
    assert produced[SeriesColumn.THROUGH_OPAQUE_ELEMENTS].tolist() == [100.0 * 0.12 + 200.0 * 0.3]


@pytest.mark.base
def test_a_surface_that_collects_nothing_adds_no_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """With α = 0 a surface's F_sh · A_sol is 0, and its plane is not evaluated: the opaque column is exactly zero.

    Catches: a switched-off absorption that still evaluates every roof plane.
    """
    counting = CountingIrradiance()
    monkeypatch.setattr(Window, "irradiance_on_plane_in_watt_per_m2", staticmethod(counting))
    dark_roof = opaque_surface(tilt_angle_in_degrees=45.0, shaded_collecting_area_in_m2=0.0)
    inputs = calculation_inputs(timesteps=1, opaque_surfaces=(dark_roof,))

    produced = produce_solar_gains(inputs)

    assert counting.planes == [(90.0, 180.0)]
    assert produced[SeriesColumn.THROUGH_OPAQUE_ELEMENTS].tolist() == [0.0]


@pytest.mark.base
def test_the_surfaces_leave_the_window_column_bit_identical() -> None:
    """The window gains are the same floats with and without opaque surfaces, on shared and on own planes.

    Catches: a plane shared with a surface that changes the order or the arithmetic of the window sum.
    """
    roof = opaque_surface(tilt_angle_in_degrees=45.0, azimuth_angle_in_degrees=90.0)
    without = produce_solar_gains(calculation_inputs(opaque_surfaces=()))
    with_surfaces = produce_solar_gains(calculation_inputs(opaque_surfaces=(opaque_surface(), roof)))

    assert with_surfaces[SeriesColumn.THROUGH_WINDOWS].tolist() == without[SeriesColumn.THROUGH_WINDOWS].tolist()
    assert without[SeriesColumn.THROUGH_OPAQUE_ELEMENTS].tolist() == [0.0, 0.0]


@pytest.mark.base
def test_the_gains_are_added_in_the_order_of_the_windows() -> None:
    """Each gain is its plane's irradiance times its collecting area, added left to right; none at all give zeros."""
    south: solar_gains.Plane = (90.0, 180.0)
    roof: solar_gains.Plane = (45.0, 180.0)
    irradiance_by_plane = {south: np.array([100.0, 0.0]), roof: np.array([200.0, 50.0])}
    shares = [solar_gains.PlaneShare(south, 0.12), solar_gains.PlaneShare(roof, 0.3), solar_gains.PlaneShare(south, 0.1)]

    gains = solar_gains.gains_in_watt(shares, irradiance_by_plane, 2)

    assert gains.tolist() == [100.0 * 0.12 + 200.0 * 0.3 + 100.0 * 0.1, 50.0 * 0.3]
    assert solar_gains.gains_in_watt([], irradiance_by_plane, 2).tolist() == [0.0, 0.0]


@pytest.mark.base
def test_weather_series_shorter_than_the_span_are_refused() -> None:
    """A series that does not cover the simulated span stops the producer, naming what is wrong.

    Catches: an error about array shapes that says nothing about the weather.
    """
    inputs = calculation_inputs(timesteps=5)

    with pytest.raises(ValueError, match="weather series"):
        produce_solar_gains(inputs)

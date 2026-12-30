"""Tests for the car-profile producer: its layering, its key, and that an edit to its code misses the cache.

The car's driving profile at the run's resolution used to be cached under the car's configuration and the
simulation parameters alone, so an edit to the calculation -- the LoadProfileGenerator's time conversion
above all -- kept serving the profiles the old code had written. It is now a producer like the weather:
its key fingerprints the producer module and the conversion it imports. These tests pin that: the
closure is exactly those modules, an edit to either moves the key, and a moved key is a miss in a real
cache directory. They also pin what the key says about the profile: it is identified by its hash, so
the same profile is one entry and a different one is another.
"""

import pathlib
import subprocess
import sys
from typing import Any, Dict

import pandas as pd
import pytest

from hisim.caching import CacheClient, CacheKey, ImportClosure, ProducerLayering
from hisim.caching.keys import CanonicalJson
from hisim.components.generic_car import profile as car_profile
from hisim.components.generic_car.profile import CarProfileInputs, produce_car_profile
from hisim.lpg import local_time
from tests.producer_probe import ProducerCopy

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


ROOT = "car_profile_probe"
CONVERSION = "local_time"
REAL_CONVERSION_IMPORT = "from hisim.lpg import local_time"


def _probe(directory: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> ProducerCopy:
    """Copy the real car-profile producer and LPG time conversion into an editable package.

    The producer's import of the conversion is rewritten to the copy, so an edit to the copied
    conversion is an edit inside the closure, exactly as in the package.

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
        modules={CONVERSION: local_time, ProducerCopy.PRODUCER: car_profile},
        rewrites={ProducerCopy.PRODUCER: {REAL_CONVERSION_IMPORT: f"from {ROOT} import {CONVERSION}"}},
    )


def _cache_key(probe: ProducerCopy, inputs: CarProfileInputs) -> CacheKey:
    """Return the key the copied producer files ``inputs`` under.

    The third-party half is a constant: the copy's closure names ``hisim`` as an outside package,
    and its version is not what these tests are about.

    Args:
        probe: the copied producer to fingerprint.
        inputs: the calculation's inputs.

    Returns:
        CacheKey: the key.
    """
    return CacheKey(
        artifact_kind=CarProfileInputs.ARTIFACT_KIND,
        code_fingerprint=probe.code_fingerprint(),
        third_party_fingerprint="pinned by the test",
        dto_json=CanonicalJson.dumps(inputs),
    )


def calculation_inputs(**overrides: Any) -> CarProfileInputs:
    """Build the inputs of a two-day, hourly run over a two-day minute profile.

    The car is at home except for a drive to the workplace on the morning of the first day.

    Args:
        **overrides: fields to replace.

    Returns:
        CarProfileInputs: the inputs.
    """
    minutes = 2 * 24 * 60
    location_codes = [1] * minutes
    distances = [0.0] * minutes
    for minute in range(8 * 60, 8 * 60 + 30):
        location_codes[minute] = 0
        distances[minute] = 500.0
    for minute in range(8 * 60 + 30, 17 * 60):
        location_codes[minute] = 2
    fields: Dict[str, Any] = {
        "location_code_per_minute": tuple(location_codes),
        "driven_distance_per_minute_in_meter": tuple(distances),
    }
    fields.update(overrides)
    arguments: Dict[str, Any] = {
        "lpg_result_key": "a" * 64,
        "car_name": "Car 1",
        "profile_start": "2021-01-01T00:00:00",
        "seconds_per_timestep": 3600,
        "timesteps": 48,
        "window_start": "2021-01-01T00:00:00",
        **fields,
    }
    return CarProfileInputs(**arguments)


@pytest.mark.base
def test_the_producer_obeys_the_layering_rule() -> None:
    """The closure is the producer, the LPG time conversion, its window offset, the key module and their packages, and nothing else.

    Catches: the producer reaching for ``hisim.utils``, ``Component`` or the simulation parameters,
    which would make it uncallable without HiSim and its key hostage to every edit of those modules.
    """
    closure = ImportClosure.of(car_profile)

    ProducerLayering.check(closure)
    assert set(closure.package_modules) == {
        "hisim",
        "hisim.caching",
        "hisim.caching.keys",
        "hisim.components",
        "hisim.components.generic_car",
        "hisim.components.generic_car.profile",
        "hisim.lpg",
        "hisim.lpg.local_time",
        "hisim.window_offset",
    }
    assert "hisim.components.generic_car.car" not in closure.package_modules
    assert "hisim.components.generic_car.driving" not in closure.package_modules
    assert "hisim.component" not in closure.package_modules
    assert set(closure.third_party_top_levels) == {"numpy", "pandas"}
    assert not closure.dynamic_import_sites


@pytest.mark.base
def test_importing_the_producer_does_not_load_the_component() -> None:
    """Importing the producer does not load the component that publishes the series.

    The LPG time conversion lives in :mod:`hisim.lpg`, whose ``__init__`` imports nothing, so importing it
    loads nothing else. Checked in a fresh interpreter because this test process has already imported the package
    for other tests.
    """
    probe = (
        "import hisim.components.generic_car.profile, sys; "
        "print(' '.join(sorted(m for m in sys.modules if m.startswith('hisim.'))))"
    )
    loaded = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout.split()

    assert "hisim.components.generic_car.profile" in loaded
    assert "hisim.components.generic_car.car" not in loaded
    assert "hisim.components.generic_car.driving" not in loaded
    assert "hisim.component" not in loaded


@pytest.mark.base
@pytest.mark.parametrize(
    ("module", "old", "new"),
    [
        (ProducerCopy.PRODUCER, "if minutes_per_timestep > 1:", "if minutes_per_timestep > 2:"),
        (CONVERSION, "# Each row is localized twice", "# Every row is localized twice"),
    ],
)
def test_an_edit_to_the_producer_or_the_conversion_misses_the_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, module: str, old: str, new: str
) -> None:
    """A profile filed before an edit to the producer or to the conversion is not found after it.

    The entry is written into a real cache directory and found again under the unchanged code; then
    one line of the copied module changes and the same inputs are looked up again.

    Catches: a key that does not follow the producer's code, which is the defect the legacy key had --
    a changed calculation kept serving the profiles the old one wrote.
    """
    probe = _probe(tmp_path / "code", monkeypatch)
    cache_directory = tmp_path / "cache"
    cache_directory.mkdir()
    client = CacheClient.from_environment()
    inputs = calculation_inputs()

    entry = client.lookup_producer(_cache_key(probe, inputs), str(cache_directory))
    assert not entry.exists
    with entry.writing() as temporary_path:
        produce_car_profile(inputs).to_csv(temporary_path, index=False)
    assert client.lookup_producer(_cache_key(probe, inputs), str(cache_directory)).exists

    source = probe.source(module)
    edited = source.replace(old, new)
    assert edited != source, "the line the edit targets has moved; point this test at another line"
    probe.write(module, edited)

    assert not client.lookup_producer(_cache_key(probe, inputs), str(cache_directory)).exists


@pytest.mark.base
def test_the_record_enters_the_key_by_its_household_and_its_name() -> None:
    """Another household, car, span or window is another key, and the minute series are not in it.

    Catches: the household or the car left out of the key (two cars sharing an entry) or the payload itself in
    the key (a key of half a million numbers).
    """
    base = calculation_inputs()
    key = CanonicalJson.dumps(base)

    assert key == CanonicalJson.dumps(calculation_inputs())
    for other in (
        {"lpg_result_key": "b" * 64}, {"car_name": "Car 2"}, {"timesteps": 24}, {"window_start": "2021-07-01T00:00:00"}, {"seconds_per_timestep": 900},
    ):
        assert CanonicalJson.dumps(calculation_inputs(**other)) != key, other
    assert "driven_distance_per_minute_in_meter" not in key
    assert "location_code_per_minute" not in key


@pytest.mark.base
def test_the_produced_profile_is_hourly_and_in_standard_time() -> None:
    """The minute profile, put onto the run's standard-time clock, is summed and voted per hour.

    In January the wall clock is standard time, so the drive from 08:00 to 08:30 is in the hour starting
    at 08:00, which carries its 15 km, and the car is at the workplace for all of the hours 09:00 to 16:00.
    Catches the profile being read in UTC, an hour earlier, as it was before hisim-midyear-windows-9g2.5.
    """
    produced = produce_car_profile(calculation_inputs())

    assert list(produced.columns) == [CarProfileInputs.LOCATION_COLUMN, CarProfileInputs.DISTANCE_COLUMN]
    assert len(produced) == 48
    distances = produced[CarProfileInputs.DISTANCE_COLUMN]
    assert float(distances.sum()) == pytest.approx(15000.0)
    assert float(distances.iloc[8]) == pytest.approx(15000.0)
    locations = produced[CarProfileInputs.LOCATION_COLUMN]
    assert list(locations.iloc[9:17]) == [2] * 8
    assert int(locations.iloc[17]) == 1
    assert int(locations.iloc[0]) == 1
    assert isinstance(produced, pd.DataFrame)


@pytest.mark.base
@pytest.mark.parametrize(
    ("overrides", "refusal"),
    [
        ({"seconds_per_timestep": 30, "timesteps": 5760}, "whole multiple"),
        ({"seconds_per_timestep": 90, "timesteps": 1920}, "whole multiple"),
    ],
    ids=[
        "sub-minute-timestep",
        "timestep-not-a-whole-number-of-minutes",
    ],
)
def test_a_run_the_producer_cannot_cut_a_profile_for_is_refused_when_the_inputs_are_built(
    overrides: Dict[str, Any], refusal: str
) -> None:
    """A timestep shorter than or not a multiple of the profile's minute is refused.

    Catches: such a run reaching the producer, where it fails as a pandas length error that names
    neither the car nor the cause.
    """
    with pytest.raises(ValueError, match=refusal):
        calculation_inputs(**overrides)


@pytest.mark.base
def test_the_location_of_a_timestep_is_its_most_frequent_minute_the_first_on_a_tie() -> None:
    """The vote over a timestep's minutes picks the most frequent location, and the earliest one on a tie.

    Catches: a rewrite of the vote that breaks ties differently, which would move the car's location in
    every timestep it changes place in the middle of.
    """
    assert car_profile.most_frequent([0, 1, 1, 2]) == 1
    assert car_profile.most_frequent([2, 1, 1, 2]) == 2
    assert car_profile.most_frequent([1, 0, 0, 1, 2]) == 1
    assert car_profile.most_frequent([0]) == 0


@pytest.mark.base
def test_a_july_window_reads_the_profile_from_its_stated_start() -> None:
    """Catches a car whose July window reads the profile as if it started on 1 January, or at its 00:00.

    A profile that states 1 July 00:00 on the wall clock as its start begins an hour before the window in
    standard time: the drive at 08:00 summer time falls into the hour starting at 07:00 of the run's clock.
    """
    inputs = calculation_inputs(profile_start="2021-07-01T00:00:00", window_start="2021-07-01T00:00:00", timesteps=24)

    produced = produce_car_profile(inputs)

    assert len(produced) == 24
    assert float(produced[CarProfileInputs.DISTANCE_COLUMN].iloc[7]) == pytest.approx(15000.0)
    assert list(produced[CarProfileInputs.LOCATION_COLUMN].iloc[8:16]) == [2] * 8

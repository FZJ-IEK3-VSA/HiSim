"""Tests for the store of LoadProfileGenerator household results (hisim/lpg/store.py).

The source is replaced by :class:`RecordingSource`, which serves a constant profile per seed and records every batch
it is asked for, so the tests see what the store computes, what it reads from the cache and what it counts.
"""

import contextlib
import json
import math
import os
import pathlib
from typing import Iterator, List, Sequence

import pytest

from hisim.caching import CacheEntryMetadata, ImportClosure
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.result_files import LpgResultFiles, LpgResultReader
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from tests.lpg.test_calcspec import chr01_calcspec

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def profile_of_seed(random_seed: int) -> LpgMinuteProfile:
    """Return a two-minute profile whose electricity is the seed, so profiles of different seeds differ.

    Args:
        random_seed: the calcspec's seed.

    Returns:
        LpgMinuteProfile: the profile.
    """
    return LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[1.0, 1.0],
        persons_at_low_activity=[0.0, 0.0],
        electricity_per_minute_in_kwh=[float(random_seed)] * 2,
        electricity_without_flexible_appliances_per_minute_in_kwh=[random_seed / 2] * 2,
        warm_water_per_minute_in_liter=[0.5, 0.5],
        inner_device_heat_gains_per_minute_in_kwh=[0.0, 0.0],
        flexibility={},
        car_states={},
        car_locations={},
        driving_distances={},
    )


class RecordingSource(LocalPylpgSource):
    """Stands in for the local LoadProfileGenerator: records every batch and hands over no files at all.

    The store reads the files it hands over with :meth:`LpgResultReader.minute_profile`, which the tests replace by
    :func:`profile_of_seed` through :meth:`install`.
    """

    def __init__(self) -> None:
        """Start with no batch asked for."""
        super().__init__(base_calculation_index=1)
        self.batches: List[List[int]] = []
        self.cache_directories: List[str] = []

    @contextlib.contextmanager
    def result_files_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[List[LpgResultFiles]]:
        """Record the batch's seeds and yield one set of files per calcspec, each naming its seed."""
        self.batches.append([calcspec.random_seed for calcspec in calcspecs])
        self.cache_directories.append(cache_directory)
        yield [LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "") for calcspec in calcspecs]

    @staticmethod
    def install(monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the reader return :func:`profile_of_seed` of the seed the files name.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """
        monkeypatch.setattr(LpgResultReader, "minute_profile", classmethod(lambda cls, files: profile_of_seed(int(files.electricity))))


@pytest.mark.base
def test_the_key_is_the_calcspec_plus_the_fingerprint_of_the_reader_and_nothing_else() -> None:
    """Catches a key that fingerprints the sources or the workspace, so an edit there would recompute every profile.

    The closure is the reader's two modules and the packages above them; ``hisim/lpg/__init__.py`` holds no
    import, or every module of the package would join it.
    """
    closure = ImportClosure.of(result_files)
    key = LpgProfileStore.key_of(chr01_calcspec())

    assert set(closure.package_modules) == {"hisim", "hisim.lpg", "hisim.lpg.result_files", "hisim.lpg.household_result"}
    assert key.artifact_kind == "lpg_household_result"
    assert key.dto_json == chr01_calcspec().canonical_json()
    assert LpgProfileStore.key_of(chr01_calcspec()) == key
    assert LpgProfileStore.key_of(chr01_calcspec(random_seed=1)).digest != key.digest


@pytest.mark.base
def test_misses_are_computed_in_one_batch_and_hits_are_read_without_the_source(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a store that asks the source once per calcspec, computes a duplicate twice, or recomputes a hit."""
    RecordingSource.install(monkeypatch)
    source = RecordingSource()
    store = LpgProfileStore(str(tmp_path), source)
    calcspecs = [chr01_calcspec(5), chr01_calcspec(3), chr01_calcspec(5)]

    cold = store.results_of(calcspecs)
    assert source.batches == [[5, 3]]
    assert source.cache_directories == [str(tmp_path)]
    assert cold == [profile_of_seed(5), profile_of_seed(3), profile_of_seed(5)]
    assert cold[0] is cold[2]

    warm = store.results_of([chr01_calcspec(3), chr01_calcspec(7), chr01_calcspec(5)])
    assert source.batches == [[5, 3], [7]]
    assert warm == [profile_of_seed(3), profile_of_seed(7), profile_of_seed(5)]
    assert store.results_of([chr01_calcspec(7)]) == [profile_of_seed(7)]
    assert source.batches == [[5, 3], [7]]


@pytest.mark.base
def test_each_newly_computed_calcspec_is_counted_once_with_its_source_and_test(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a hit counted as computed, a duplicate counted twice, or a line without the source or the test's id."""
    RecordingSource.install(monkeypatch)
    store = LpgProfileStore(str(tmp_path), RecordingSource())

    store.results_of([chr01_calcspec(5), chr01_calcspec(5)])
    store.results_of([chr01_calcspec(5), chr01_calcspec(6)])

    count = tmp_path / "lpg" / "newly_computed" / f"{os.getpid()}.jsonl"
    lines = [json.loads(line) for line in count.read_text(encoding="utf-8").splitlines()]
    assert [line["calcspec"]["random_seed"] for line in lines] == [5, 6]
    assert lines[0]["calcspec"] == json.loads(chr01_calcspec(5).canonical_json())
    assert {line["source"] for line in lines} == {"LOCAL_PYLPG"}
    assert all("test_each_newly_computed_calcspec_is_counted_once" in line["test"] for line in lines)


@pytest.mark.base
def test_nothing_is_counted_or_written_when_every_calcspec_is_a_hit(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a count written for a batch the cache answered whole."""
    RecordingSource.install(monkeypatch)
    LpgProfileStore(str(tmp_path / "seed"), RecordingSource()).results_of([chr01_calcspec(5)])
    source = RecordingSource()

    LpgProfileStore([str(tmp_path / "empty"), str(tmp_path / "seed")], source).results_of([chr01_calcspec(5)])

    assert not source.batches
    assert not (tmp_path / "empty" / "lpg").exists()


@pytest.mark.base
def test_an_entry_records_its_key_and_an_entry_that_disagrees_with_it_is_computed_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches an entry whose metadata does not name the calcspec it holds, or a tampered entry read as a hit."""
    RecordingSource.install(monkeypatch)
    source = RecordingSource()
    store = LpgProfileStore(str(tmp_path), source)
    store.results_of([chr01_calcspec(5)])
    entry = store.entry_of(chr01_calcspec(5))

    assert entry.exists
    assert os.path.basename(entry.path).startswith("lpg_household_result_")
    metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path))
    assert metadata.read_text(encoding="utf-8") == LpgProfileStore.key_of(chr01_calcspec(5)).material

    metadata.write_text("another key", encoding="utf-8")
    store.results_of([chr01_calcspec(5)])
    assert source.batches == [[5], [5]]


@pytest.mark.base
def test_a_profile_written_to_an_entry_reads_back_bit_for_bit(tmp_path: pathlib.Path) -> None:
    """Catches an entry format that changes a value it stores: a last bit, a sign of zero, an int, a nested car value."""
    profile = LpgMinuteProfile(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[2.0, 1.0, 0.0],
        persons_at_low_activity=[0.0, 1.0, 2.0],
        electricity_per_minute_in_kwh=[0.1 + 0.2, 1e-17, 0.0014992736178730055],
        electricity_without_flexible_appliances_per_minute_in_kwh=[0.1, -0.0, 7e-300],
        warm_water_per_minute_in_liter=[0, 3, -0.0],
        inner_device_heat_gains_per_minute_in_kwh=[1 / 3, 2 / 3, 5e-324],
        flexibility={},
        car_states={"Values": ["Parked", "Driving"], "StartTime": "2021-01-01T00:00:00"},
        car_locations={"Values": [1.5, 2.0], "HouseKey": {"HouseholdName": "CHR01"}},
        driving_distances={"Values": [0.0, 12.25]},
    )
    entry = LpgProfileStore(str(tmp_path), RecordingSource()).entry_of(chr01_calcspec())

    LpgProfileStore.write_entry(entry, profile)
    read_back = LpgProfileStore.read_entry(entry.path)

    assert read_back == profile
    assert [type(value) for value in read_back.warm_water_per_minute_in_liter] == [int, int, float]
    assert math.copysign(1.0, read_back.warm_water_per_minute_in_liter[2]) == -1.0
    assert math.copysign(1.0, read_back.electricity_without_flexible_appliances_per_minute_in_kwh[1]) == -1.0
    assert CacheEntryMetadata.describes(entry.path)


@pytest.mark.base
def test_an_entry_of_another_layout_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches an entry of the old layout (a list of profiles) or with other fields read as a profile with series missing."""
    old_layout = tmp_path / "list.cache"
    old_layout.write_text(json.dumps([vars(profile_of_seed(1))]), encoding="utf-8")
    other_fields = tmp_path / "fields.cache"
    other_fields.write_text(json.dumps({"start_time": "2021-01-01T00:00:00", "data": "a,b"}), encoding="utf-8")

    with pytest.raises(TypeError, match="not the fields of one minute profile"):
        LpgProfileStore.read_entry(str(old_layout))
    with pytest.raises(TypeError):
        LpgProfileStore.read_entry(str(other_fields))

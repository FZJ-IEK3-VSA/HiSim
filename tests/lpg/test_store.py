"""Tests for the LoadProfileGenerator profile store (hisim/lpg/store.py) and its integration with PreparedDiskCache.

Disk-cache lookup, locking, duplicate removal and SIGTERM cleanup live once in
:class:`hisim.preparation.disk_cache.PreparedDiskCache` (tested in ``tests/preparation/test_disk_cache.py``). These
tests cover what :class:`LpgProfileStore` owns: its producer key closure, running the LPG source for missing calcspecs,
serialising and deserialising household entries bit for bit, counting delivered calcspecs, keeping shipped profiles off
disk, and surviving partial batch failures through :meth:`PreparedDiskCache.resolve`.
"""

import contextlib
import dataclasses
import json
import math
import os
import pathlib
from typing import Iterator, List, Sequence, Union

import pytest

from hisim.caching import CacheEntryMetadata, ImportClosure
from hisim.components.lpg_household import LpgHouseholdConfig
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFiles, LpgResultReader
from hisim.lpg.sources import LocalPylpgSource, ShippedProfileRequest
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import FailedRequest, PreparationStep
from hisim.simulationparameters import SimulationParameters
from tests.lpg.test_calcspec import chr01_calcspec
from tests.preparation.doubles import parameters_with_cache

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def profile_of_seed(random_seed: int) -> LpgHouseholdResult:
    """Return a two-minute profile whose electricity is the seed, so profiles of different seeds differ.

    Args:
        random_seed: the calcspec's seed.

    Returns:
        LpgHouseholdResult: the profile.
    """
    return LpgHouseholdResult(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[1.0, 1.0],
        persons_at_low_activity=[0.0, 0.0],
        electricity_per_minute_in_kwh=[float(random_seed)] * 2,
        electricity_without_flexible_appliances_per_minute_in_kwh=[random_seed / 2] * 2,
        warm_water_per_minute_in_liter=[0.5, 0.5],
        inner_device_heat_gains_per_minute_in_kwh=[0.0, 0.0],
        cars=[],
        flexibility_events=[],
    )


class RecordingSource(LocalPylpgSource):
    """Stands in for the local LoadProfileGenerator: records every batch and hands over no files at all.

    The store reads the files it hands over with :meth:`LpgResultReader.household_result`, which the tests replace by
    :func:`profile_of_seed` through :meth:`install`.
    """

    def __init__(self) -> None:
        """Start with no batch asked for."""
        super().__init__(base_calculation_index=1)
        self.batches: List[List[int]] = []
        self.cache_directories: List[str] = []

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Record the batch's seeds and yield one set of files per calcspec, each naming its seed."""
        self.batches.append([calcspec.random_seed for calcspec in calcspecs])
        self.cache_directories.append(cache_directory)
        yield (LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "") for calcspec in calcspecs)

    @staticmethod
    def install(monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the reader return :func:`profile_of_seed` of the seed the files name.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """
        monkeypatch.setattr(LpgResultReader, "household_result", classmethod(lambda cls, files: profile_of_seed(int(files.electricity))))


def lpg_step_with_source(source: LocalPylpgSource, cache_directory: pathlib.Path) -> PreparationStep:
    """Return the LPG preparation step bound to a stand-in source for tests."""
    return dataclasses.replace(
        LpgHouseholdConfig.PREPARATION_STEPS[0],
        produce_missing=lambda requests, _parameters: LpgProfileStore(source).results_of(requests, str(cache_directory)),
    )


def newly_computed_seeds(cache_directory: pathlib.Path) -> List[int]:
    """Return the seed of every household counted as newly computed below a cache directory, sorted, by every process."""
    counts = (cache_directory / "lpg" / "newly_computed").glob("*.jsonl")
    return sorted(json.loads(line)["calcspec"]["random_seed"] for count in counts for line in count.read_text(encoding="utf-8").splitlines())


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
    step = lpg_step_with_source(source, tmp_path)
    calcspecs = [chr01_calcspec(5), chr01_calcspec(3), chr01_calcspec(5)]

    cold = PreparedDiskCache.resolve(step, calcspecs, parameters_with_cache(tmp_path))
    assert source.batches == [[5, 3]]
    assert source.cache_directories == [str(tmp_path)]
    assert cold == [profile_of_seed(5), profile_of_seed(3), profile_of_seed(5)]
    assert cold[0] is cold[2]

    warm = PreparedDiskCache.resolve(step, [chr01_calcspec(3), chr01_calcspec(7), chr01_calcspec(5)], parameters_with_cache(tmp_path))
    assert source.batches == [[5, 3], [7]]
    assert warm == [profile_of_seed(3), profile_of_seed(7), profile_of_seed(5)]
    assert PreparedDiskCache.resolve(step, [chr01_calcspec(7)], parameters_with_cache(tmp_path)) == [profile_of_seed(7)]
    assert source.batches == [[5, 3], [7]]


@pytest.mark.base
def test_each_newly_computed_calcspec_is_counted_once_with_its_source_and_test(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a hit counted as computed, a duplicate counted twice, or a line without the source or the test's id."""
    RecordingSource.install(monkeypatch)
    step = lpg_step_with_source(RecordingSource(), tmp_path)

    PreparedDiskCache.resolve(step, [chr01_calcspec(5), chr01_calcspec(5)], parameters_with_cache(tmp_path))
    PreparedDiskCache.resolve(step, [chr01_calcspec(5), chr01_calcspec(6)], parameters_with_cache(tmp_path))

    count = tmp_path / "lpg" / "newly_computed" / f"{os.getpid()}.jsonl"
    lines = [json.loads(line) for line in count.read_text(encoding="utf-8").splitlines()]
    assert [line["calcspec"]["random_seed"] for line in lines] == [5, 6]
    beside_the_entries = {path.relative_to(tmp_path).parts[0] for path in tmp_path.rglob("*") if path.is_file() and ".cache" not in path.name}
    assert beside_the_entries == {"lpg", "locks"}, "the store writes nothing but its count"
    assert lines[0]["calcspec"] == json.loads(chr01_calcspec(5).canonical_json())
    assert {(line["source"], line["newly_computed"]) for line in lines} == {("LOCAL_PYLPG", True)}
    assert all("test_each_newly_computed_calcspec_is_counted_once" in line["test"] for line in lines)


@pytest.mark.base
def test_a_household_that_cannot_be_saved_is_not_counted(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a household counted before it is on disk: the count would name one that the next run computes and counts again."""
    RecordingSource.install(monkeypatch)

    def refuse(_path: str, _profile: LpgHouseholdResult) -> None:
        raise OSError("no space left")

    step = dataclasses.replace(lpg_step_with_source(RecordingSource(), tmp_path), write_entry=refuse)
    with pytest.raises(OSError, match="no space left"):
        PreparedDiskCache.resolve(step, [chr01_calcspec(5)], parameters_with_cache(tmp_path))

    assert not newly_computed_seeds(tmp_path)


@pytest.mark.base
def test_nothing_is_counted_or_written_when_every_calcspec_is_a_hit(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a count written for a batch the cache answered whole."""
    RecordingSource.install(monkeypatch)
    seed_step = lpg_step_with_source(RecordingSource(), tmp_path / "seed")
    PreparedDiskCache.resolve(seed_step, [chr01_calcspec(5)], parameters_with_cache(tmp_path / "seed"))
    source = RecordingSource()
    hit_step = lpg_step_with_source(source, tmp_path / "empty")

    PreparedDiskCache.resolve(hit_step, [chr01_calcspec(5)], parameters_with_cache(tmp_path / "empty", tmp_path / "seed"))

    assert not source.batches
    assert not (tmp_path / "empty" / "lpg").exists()


@pytest.mark.base
def test_a_profile_written_to_an_entry_reads_back_bit_for_bit(tmp_path: pathlib.Path) -> None:
    """Catches an entry format that changes a value it stores: a last bit, a sign of zero, an int, a car or an event."""
    profile = LpgHouseholdResult(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[2.0, 1.0, 0.0],
        persons_at_low_activity=[0.0, 1.0, 2.0],
        electricity_per_minute_in_kwh=[0.1 + 0.2, 1e-17, 0.0014992736178730055],
        electricity_without_flexible_appliances_per_minute_in_kwh=[0.1, -0.0, 7e-300],
        warm_water_per_minute_in_liter=[0, 3, -0.0],
        inner_device_heat_gains_per_minute_in_kwh=[1 / 3, 2 / 3, 5e-324],
        cars=[
            LpgCarRecord("Car 1", "CHR01", location_code_per_minute=[1, 0, 2], driven_distance_per_minute_in_meter=[0.0, 498.00000000000006, -0.0]),
            LpgCarRecord("Car 2", "CHR01", location_code_per_minute=[1, 1, 1], driven_distance_per_minute_in_meter=[0, 0.0, 0.0]),
        ],
        flexibility_events=[
            LpgFlexibilityEvent(
                device_name="Dryer",
                device_category_name="Dryers",
                earliest_start_in_minutes_after_profile_start=-906,
                latest_start_in_minutes_after_profile_start=534,
                duration_in_minutes=2,
                electricity_per_minute_in_watt=[0.0, 20.8519255737705],
                inner_device_heat_gains_per_minute_in_watt=[0.0, 2.7566245608524604],
                warm_water_per_minute_in_liter=[0.0, 0.0],
            )
        ],
    )
    entry = PreparedDiskCache.lookup(LpgProfileStore.key_of(chr01_calcspec()), str(tmp_path))

    with entry.writing() as temporary_path:
        LpgProfileStore.write_entry(temporary_path, profile)
    read_back = LpgProfileStore.read_entry(entry.path)

    assert read_back == profile
    assert isinstance(read_back.cars[1], LpgCarRecord) and isinstance(read_back.flexibility_events[0], LpgFlexibilityEvent)
    assert [type(value) for value in read_back.cars[1].driven_distance_per_minute_in_meter] == [int, float, float]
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

    with pytest.raises(TypeError, match="not the fields of one household result"):
        LpgProfileStore.read_entry(str(old_layout))
    with pytest.raises(TypeError):
        LpgProfileStore.read_entry(str(other_fields))


@pytest.mark.base
def test_the_producer_answers_calcspecs_in_one_batch_and_shipped_profiles_without_disk_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches calcspecs asked once per household, a shipped profile cached on disk, or requests reordered."""
    RecordingSource.install(monkeypatch)
    batches: List[List[int]] = []

    def results_of(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[LpgHouseholdResult]:
        del store, cache_directory
        batches.append([calcspec.random_seed for calcspec in calcspecs])
        for calcspec in calcspecs:
            yield profile_of_seed(calcspec.random_seed)

    monkeypatch.setattr(LpgProfileStore, "results_of", results_of)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.cache_directories = [str(tmp_path)]
    shipped = ShippedProfileRequest(profile_name="shipped", result_files=LpgResultFiles("7", "", "", "", "", ""))
    lpg_step = LpgHouseholdConfig.PREPARATION_STEPS[0]

    assert LpgProfileStore.is_cached(chr01_calcspec(5)) is True
    assert LpgProfileStore.is_cached(shipped) is False

    profiles = PreparedDiskCache.resolve(lpg_step, [chr01_calcspec(5), shipped, chr01_calcspec(9)], parameters)

    assert profiles == [profile_of_seed(5), profile_of_seed(7), profile_of_seed(9)]
    assert batches == [[5, 9]]
    assert len(list(tmp_path.glob("lpg_household_result_*.cache"))) == 2, "shipped profile is never written to disk"
    assert PreparedDiskCache.resolve(lpg_step, [shipped], parameters) == [profile_of_seed(7)]
    assert batches == [[5, 9]], "no calcspec, no store"

    with pytest.raises(ValueError, match="calls of their own"):
        list(LpgProfileStore.produce_household_results([chr01_calcspec(5), shipped], parameters))
    assert not list(LpgProfileStore.produce_household_results([], None)), "nothing asked, nothing looked up"


@pytest.mark.base
def test_a_household_that_fails_is_answered_and_the_others_are_computed_and_kept(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches one failed household losing the others of its batch, or its failure swallowed, re-wrapped or cached.

    The generator dies at seed 7 of 5, 7 and 9: 5 and 9 are answered, cached and counted before the next starts,
    and only 7 is computed again.
    """
    RecordingSource.install(monkeypatch)
    failure = RuntimeError("the generator died")
    computed: List[int] = []

    def answer_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> Union[LpgResultFiles, FailedRequest]:
        del source, calculation_index
        saved = newly_computed_seeds(pathlib.Path(cache_directory))
        assert saved == sorted({seed for seed in computed if seed != 7}), "a household is saved and counted before the next is computed"
        computed.append(calcspec.random_seed)
        return FailedRequest("CHR01: died", failure) if calcspec.random_seed == 7 else LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "")

    monkeypatch.setattr(LocalPylpgSource, "answer_of", answer_of)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.lpg_source = LpgSourceKind.LOCAL_PYLPG
    parameters.cache_directories = [str(tmp_path)]
    batch = [chr01_calcspec(5), chr01_calcspec(7), chr01_calcspec(9)]
    lpg_step = LpgHouseholdConfig.PREPARATION_STEPS[0]

    first = PreparedDiskCache.resolve(lpg_step, batch, parameters)
    assert first == [profile_of_seed(5), FailedRequest("CHR01: died", failure), profile_of_seed(9)]
    assert newly_computed_seeds(tmp_path) == [5, 9]
    assert PreparedDiskCache.resolve(lpg_step, batch, parameters) == first
    assert computed == [5, 7, 9, 7]

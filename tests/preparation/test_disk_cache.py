"""Tests for the shared prepared-series disk cache (hisim/preparation/disk_cache.py).

Covers the single disk-cache lifecycle shared by every prepared series kind: lookup without locking, per-entry locking
in sorted order (no deadlock on opposite-order overlapping batches), re-checking under lock, streaming save-and-count
as each result arrives, recovery after failure or SIGKILL, SIGTERM cleanup, Windows fallback without ``fcntl``, and a
real two-process concurrency test for every disk-cached :class:`PreparedKind`.
"""

import dataclasses
import json
import multiprocessing
import os
import pathlib
import signal
import sys
import tempfile
import threading
import time
from multiprocessing.synchronize import Barrier as ProcessBarrier, Event as ProcessEvent
from typing import Any, Callable, ClassVar, Iterator, List, Optional, Sequence, Tuple, Union
from unittest import mock

import numpy as np
import pandas as pd
import pytest

from hisim.caching import CacheEntryMetadata
from hisim.caching.client import CacheEntry
from hisim.caching.keys import CacheKey
from hisim.components.building import BuildingConfig, solar_gains
from hisim.components.building.preparation import SolarGainSeries, SolarGainsStep
from hisim.components.generic_car import CarDrivingConfig
from hisim.components.generic_car.driving import CarDrivingSeries
from hisim.components.generic_car.profile import CarProfileInputs
from hisim.components.generic_pv_system import PvSeriesColumn, PVSystemConfig
from hisim.components.generic_pv_system.preparation import PvPowerRatioSeries, PvSeriesStep
from hisim.components.lpg_household import LpgHouseholdConfig
from hisim.components.weather import WeatherConfig
from hisim.components.weather.preparation import WeatherSeriesStep, WeatherYearSeries
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import household_result
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFiles, LpgResultReader
from hisim.lpg.sources import LocalPylpgSource
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import CountedResult, FailedRequest, PreparationStep, PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.lpg.test_calcspec import chr01_calcspec
from tests.preparation.doubles import NumberRequest, numbers_of

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


def read_number_entry(path: str, request: NumberRequest) -> int:
    """Read one integer cache entry written by :func:`write_number_entry`."""
    del request
    return int(pathlib.Path(path).read_text(encoding="utf-8"))


def write_number_entry(path: str, value: int) -> None:
    """Write one integer cache entry as plain text."""
    pathlib.Path(path).write_text(str(value), encoding="utf-8")


def number_step(produce_missing: Callable[[Sequence[NumberRequest], Any], Any]) -> PreparationStep:
    """Return a disk-cached :class:`PreparationStep` over :class:`NumberRequest`."""
    return PreparationStep(
        kind=PreparedKind.WEATHER_SERIES,
        requests_of=numbers_of,
        produce_missing=produce_missing,
        key_module=household_result,
        read_entry=read_number_entry,
        write_entry=write_number_entry,
    )


class DiskCall(threading.Thread):
    """One caller of :meth:`PreparedDiskCache.resolve` in a daemon thread with a miss synchronisation hook."""

    TIME_LIMIT_IN_SECONDS: ClassVar[float] = 20.0
    WATCHED_IN_SECONDS: ClassVar[float] = 0.3

    def __init__(
        self,
        cache_directory: pathlib.Path,
        step: PreparationStep,
        numbers: Sequence[int],
        after_first_lookups: Callable[[], Any] = lambda: None,
    ) -> None:
        """Bind the caller to its cache directory, its step and the numbers it asks for, and start it."""
        super().__init__(daemon=True)
        self.cache_directory = cache_directory
        self.step = step
        self.requests = [NumberRequest(number) for number in numbers]
        self.after_first_lookups = after_first_lookups
        self.has_missed = threading.Event()
        self.answer: Optional[List[Any]] = None
        self.failure: Optional[Exception] = None
        self.start()

    def run(self) -> None:
        """Resolve the requests, signalling once the initial unlocked lookups have finished."""
        try:
            self.answer = PreparedDiskCache.resolve(self.step, self.requests, None, cache_locations=str(self.cache_directory))
        except RuntimeError as failure:
            self.failure = failure

    def results(self) -> Optional[List[Any]]:
        """Wait for the thread and return its results, failing the test on a deadlock."""
        self.join(self.TIME_LIMIT_IN_SECONDS)
        assert not self.is_alive(), "the shared disk cache did not answer: a caller waits for a lock nobody releases"
        return self.answer


def _hold_until_killed(cache_directory: pathlib.Path, is_computing: ProcessEvent) -> None:
    """Miss NumberRequest(5) in a separate process and block inside the producer until SIGKILL."""

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        is_computing.set()
        time.sleep(DiskCall.TIME_LIMIT_IN_SECONDS)
        for request in requests:
            yield request.number * 10

    PreparedDiskCache.resolve(number_step(produce), [NumberRequest(5)], None, cache_locations=str(cache_directory))


def _compute_with_tempdir_until_terminated(cache_directory: pathlib.Path) -> None:
    """Create a temporary directory inside the producer and wait until SIGTERM triggers cleanup."""

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        with tempfile.TemporaryDirectory(prefix="work_", dir=str(cache_directory)) as folder:
            pathlib.Path(folder, "begun").touch()
            time.sleep(DiskCall.TIME_LIMIT_IN_SECONDS)
            for request in requests:
                yield request.number * 10

    PreparedDiskCache.resolve(number_step(produce), [NumberRequest(5)], None, cache_locations=str(cache_directory))


def _two_process_worker(
    kind_value: str,
    cache_directory_str: str,
    counter_path_str: str,
    missed_barrier: ProcessBarrier,
    result_path_str: str,
) -> None:
    """Run one prepared kind in an isolated process, synchronising right after the initial cache miss.

    Both processes observe ``entry.exists == False`` before either acquires the lock, then race to lock, re-check,
    compute (appending a line to ``counter_path_str``), save, and write a deterministic summary to ``result_path_str``.
    """
    kind = PreparedKind(kind_value)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    parameters.cache_directories = [cache_directory_str]
    parameters.lpg_source = LpgSourceKind.LOCAL_PYLPG

    original_lookup = PreparedDiskCache.lookup
    first_lookup_done = False

    def synchronised_lookup(key: CacheKey, cache_locations: Any) -> CacheEntry:
        nonlocal first_lookup_done
        entry = original_lookup(key, cache_locations)
        if not first_lookup_done:
            first_lookup_done = True
            assert not entry.exists, f"expected initial cache miss for {kind.name}"
            missed_barrier.wait(timeout=DiskCall.TIME_LIMIT_IN_SECONDS)
        return entry

    mock.patch.object(PreparedDiskCache, "lookup", staticmethod(synchronised_lookup)).start()

    def record_computation() -> None:
        with open(counter_path_str, "a", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()}\n")

    step: PreparationStep
    request: Any
    summary: Any

    if kind is PreparedKind.WEATHER_SERIES:
        step = WeatherConfig.PREPARATION_STEPS[0]
        [request] = WeatherSeriesStep.requests_of(WeatherConfig.preset_aachen("Weather"), parameters, {})

        def produce_weather(requests: Sequence[Any], params: Any) -> Iterator[WeatherYearSeries]:
            del params
            for _req in requests:
                record_computation()
                time.sleep(0.05)
                yield fft.synthetic_weather_year(24, seconds_per_timestep=3600, first_irradiance=123.0)

        step = dataclasses.replace(step, produce_missing=produce_weather)
        [weather] = PreparedDiskCache.resolve(step, [request], parameters)
        summary = {"t_out_0": float(weather.temperature_outside_in_celsius[0]), "dni_0": float(weather.direct_normal_irradiance_in_watt_per_square_meter[0])}

    elif kind is PreparedKind.PV_POWER_RATIO_SERIES:
        step = PVSystemConfig.PREPARATION_STEPS[0]
        upstream = {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=fft.synthetic_weather_year(24)),)}
        [request] = PvSeriesStep.requests_of(PVSystemConfig.preset_rooftop("PV"), parameters, upstream)

        def produce_pv(requests: Sequence[Any], params: Any) -> Iterator[PvPowerRatioSeries]:
            del params
            for req in requests:
                record_computation()
                time.sleep(0.05)
                frame = pd.DataFrame({column.value: np.full(req.number_of_timesteps, 0.25 + index * 0.1) for index, column in enumerate(PvSeriesColumn)})
                yield PvPowerRatioSeries.of_frame(frame, req.number_of_timesteps, "test")

        step = dataclasses.replace(step, produce_missing=produce_pv)
        [pv] = PreparedDiskCache.resolve(step, [request], parameters)
        summary = {"ac_0": float(pv.ac_power_ratio[0]), "dc_0": float(pv.dc_power_ratio[0]), "len": len(pv.ac_power_ratio)}

    elif kind is PreparedKind.BUILDING_SOLAR_GAIN_SERIES:
        step = BuildingConfig.PREPARATION_STEPS[0]
        upstream = {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=fft.synthetic_weather_year(24)),)}
        [request] = SolarGainsStep.requests_of(BuildingConfig.preset_german_single_family_home("Building"), parameters, upstream)

        def produce_gains(requests: Sequence[Any], params: Any) -> Iterator[SolarGainSeries]:
            del params
            for req in requests:
                record_computation()
                time.sleep(0.05)
                frame = pd.DataFrame(
                    {
                        solar_gains.SeriesColumn.THROUGH_WINDOWS.value: np.full(req.timesteps, 42.5),
                        solar_gains.SeriesColumn.THROUGH_OPAQUE_ELEMENTS.value: np.full(req.timesteps, 11.25),
                    }
                )
                yield SolarGainSeries.of_frame(frame, req.timesteps, "test")

        step = dataclasses.replace(step, produce_missing=produce_gains)
        [gains] = PreparedDiskCache.resolve(step, [request], parameters)
        summary = {"win_0": float(gains.solar_gain_through_windows_in_watt[0]), "opq_0": float(gains.solar_gain_through_opaque_elements_in_watt[0])}

    elif kind is PreparedKind.CAR_DRIVING_SERIES:
        step = CarDrivingConfig.PREPARATION_STEPS[0]
        minutes = 3 * 24 * 60
        request = CarProfileInputs(
            lpg_result_key="b" * 64,
            car_name="Car 1",
            profile_start="2021-01-01T00:00:00",
            seconds_per_timestep=3600,
            timesteps=24,
            window_start="2021-01-01T00:00:00",
            location_code_per_minute=[1] * minutes,
            driven_distance_per_minute_in_meter=[10.0] * minutes,
        )

        def produce_car(requests: Sequence[Any], params: Any) -> Iterator[CarDrivingSeries]:
            del params
            for req in requests:
                record_computation()
                time.sleep(0.05)
                frame = pd.DataFrame({CarProfileInputs.LOCATION_COLUMN: [1] * req.timesteps, CarProfileInputs.DISTANCE_COLUMN: [600.0] * req.timesteps})
                yield CarDrivingSeries.of_frame(frame, req.timesteps, "test")

        step = dataclasses.replace(step, produce_missing=produce_car)
        [car] = PreparedDiskCache.resolve(step, [request], parameters)
        summary = {"loc_0": int(car.location_code[0]), "dist_0": float(car.driven_distance_in_meter[0])}

    elif kind is PreparedKind.LPG_HOUSEHOLD_RESULT:
        step = LpgHouseholdConfig.PREPARATION_STEPS[0]
        request = chr01_calcspec(5)

        def fake_answer_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> LpgResultFiles:
            del source, calculation_index, cache_directory
            record_computation()
            time.sleep(0.05)
            return LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "")

        def fake_reader(cls: Any, files: LpgResultFiles) -> LpgHouseholdResult:
            del cls
            seed = int(files.electricity)
            return LpgHouseholdResult(
                start_time="2021-01-01T00:00:00",
                persons_at_high_activity=[1.0, 1.0],
                persons_at_low_activity=[0.0, 0.0],
                electricity_per_minute_in_kwh=[float(seed), float(seed)],
                electricity_without_flexible_appliances_per_minute_in_kwh=[float(seed) / 2, float(seed) / 2],
                warm_water_per_minute_in_liter=[0.5, 0.5],
                inner_device_heat_gains_per_minute_in_kwh=[0.1, 0.1],
                cars=[LpgCarRecord("Car 1", "CHR01", [1, 1], [0.0, 0.0])],
                flexibility_events=[],
            )

        mock.patch.object(LocalPylpgSource, "answer_of", fake_answer_of).start()
        mock.patch.object(LpgResultReader, "household_result", classmethod(fake_reader)).start()
        [household] = PreparedDiskCache.resolve(step, [request], parameters)
        summary = {"elec_0": float(household.electricity_per_minute_in_kwh[0]), "car": household.cars[0].car_name}

    else:
        raise ValueError(f"Unexpected kind: {kind}")

    pathlib.Path(result_path_str).write_text(json.dumps(summary), encoding="utf-8")


@pytest.mark.parametrize(
    "kind",
    [
        PreparedKind.WEATHER_SERIES,
        PreparedKind.PV_POWER_RATIO_SERIES,
        PreparedKind.BUILDING_SOLAR_GAIN_SERIES,
        PreparedKind.CAR_DRIVING_SERIES,
        PreparedKind.LPG_HOUSEHOLD_RESULT,
    ],
    ids=lambda kind: kind.value,
)
def test_two_processes_missing_the_same_entry_of_any_kind_compute_it_once(tmp_path: pathlib.Path, kind: PreparedKind) -> None:
    """Catches missing inter-process locking or re-lookup on any prepared kind: two processes compute the entry once."""
    cache_directory = tmp_path / "cache"
    cache_directory.mkdir()
    counter_path = tmp_path / "computations.txt"
    result_paths = [tmp_path / f"result_{index}.json" for index in range(2)]
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)

    processes = [
        context.Process(
            target=_two_process_worker,
            args=(kind.value, str(cache_directory), str(counter_path), barrier, str(result_paths[index])),
        )
        for index in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(DiskCall.TIME_LIMIT_IN_SECONDS)
        assert not process.is_alive(), f"worker for {kind.name} hung"
        assert process.exitcode == 0, f"worker for {kind.name} failed with exit code {process.exitcode}"

    computations = counter_path.read_text(encoding="utf-8").splitlines()
    assert len(computations) == 1, f"{kind.name} was computed {len(computations)} times across two processes instead of once"
    first_result = json.loads(result_paths[0].read_text(encoding="utf-8"))
    second_result = json.loads(result_paths[1].read_text(encoding="utf-8"))
    assert first_result == second_result
    assert len(list(cache_directory.glob(f"{kind.value}_*.cache"))) == 1
    assert len(list((cache_directory / "locks").glob(f"{kind.value}_*.lock"))) == 1
    if kind is PreparedKind.LPG_HOUSEHOLD_RESULT:
        counts = list((cache_directory / "lpg" / "newly_computed").glob("*.jsonl"))
        lines = [line for path in counts for line in path.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 1


def test_step_requires_both_read_entry_and_write_entry_or_neither() -> None:
    """Catches a step declaring only half of its disk-cache codec."""
    with pytest.raises(ValueError, match="must state both read_entry and write_entry"):
        PreparationStep(
            kind=PreparedKind.WEATHER_SERIES,
            requests_of=numbers_of,
            produce_missing=lambda requests, _params: [],
            key_module=household_result,
            read_entry=read_number_entry,
        )
    with pytest.raises(ValueError, match="must state both read_entry and write_entry"):
        PreparationStep(
            kind=PreparedKind.WEATHER_SERIES,
            requests_of=numbers_of,
            produce_missing=lambda requests, _params: [],
            key_module=household_result,
            write_entry=write_number_entry,
        )


def test_tampered_metadata_is_discarded_and_recomputed(tmp_path: pathlib.Path) -> None:
    """Catches a tampered cache entry read as a hit instead of recomputed."""
    calls: List[List[int]] = []

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        calls.append([request.number for request in requests])
        for request in requests:
            yield request.number * 10

    step = number_step(produce)
    assert PreparedDiskCache.resolve(step, [NumberRequest(5)], None, cache_locations=str(tmp_path)) == [50]
    entry = PreparedDiskCache.lookup(step.cache_key_of(NumberRequest(5)), str(tmp_path))
    assert entry.exists
    metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path))
    assert metadata.read_text(encoding="utf-8") == step.cache_key_of(NumberRequest(5)).material

    metadata.write_text("another key", encoding="utf-8")
    assert PreparedDiskCache.resolve(step, [NumberRequest(5)], None, cache_locations=str(tmp_path)) == [50]
    assert calls == [[5], [5]]


def test_an_entry_two_threads_miss_is_computed_once_and_a_disjoint_entry_does_not_wait(tmp_path: pathlib.Path) -> None:
    """Catches a caller that recomputes after waiting, or one blocked by a lock on an entry it does not need."""
    is_computing = threading.Event()
    may_finish = threading.Event()
    second_batches: List[List[int]] = []
    counted: List[int] = []

    def first_produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[CountedResult]:
        is_computing.set()
        assert may_finish.wait(DiskCall.TIME_LIMIT_IN_SECONDS)
        for request in requests:
            yield CountedResult(result=request.number * 10, on_saved=lambda _dir, num=request.number: counted.append(num))

    def second_produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[CountedResult]:
        second_batches.append([request.number for request in requests])
        for request in requests:
            yield CountedResult(result=request.number * 10, on_saved=lambda _dir, num=request.number: counted.append(num))

    first = DiskCall(tmp_path, number_step(first_produce), [5])
    assert is_computing.wait(DiskCall.TIME_LIMIT_IN_SECONDS)

    second = DiskCall(tmp_path, number_step(second_produce), [5, 3])
    disjoint = DiskCall(tmp_path, number_step(lambda reqs, _p: [r.number * 10 for r in reqs]), [7])
    assert disjoint.results() == [70]
    may_finish.set()

    assert first.results() == [50]
    assert second.results() == [50, 30]
    assert second_batches == [[3]]
    assert sorted(counted) == [3, 5]


def test_overlapping_batches_in_opposite_order_both_finish(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches locks taken in request order instead of sorted order, which deadlocks overlapping opposite-order batches."""
    import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows

    flock = fcntl.flock

    def lock_and_pause(lock_file: Any, operation: int) -> None:
        flock(lock_file, operation)
        time.sleep(0.05)

    monkeypatch.setattr(fcntl, "flock", lock_and_pause)
    both_missed = threading.Barrier(2, timeout=DiskCall.TIME_LIMIT_IN_SECONDS)
    original_lookup = PreparedDiskCache.lookup
    counts_by_thread: dict[int, int] = {}

    def barrier_lookup(key: CacheKey, locations: Any) -> CacheEntry:
        entry = original_lookup(key, locations)
        tid = threading.get_ident()
        counts_by_thread[tid] = counts_by_thread.get(tid, 0) + 1
        if counts_by_thread[tid] == 2:
            both_missed.wait()
        return entry

    monkeypatch.setattr(PreparedDiskCache, "lookup", staticmethod(barrier_lookup))
    computed: List[int] = []
    lock = threading.Lock()

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        for request in requests:
            with lock:
                computed.append(request.number)
            yield request.number * 10

    first = DiskCall(tmp_path, number_step(produce), [5, 7])
    second = DiskCall(tmp_path, number_step(produce), [7, 5])

    assert first.results() == [50, 70]
    assert second.results() == [70, 50]
    assert sorted(computed) == [5, 7]


def test_a_caller_waits_for_a_failing_producer_and_then_computes_itself(tmp_path: pathlib.Path) -> None:
    """Catches a failure leaving the entry locked or letting a waiting caller run concurrently."""
    is_computing = threading.Event()
    may_finish = threading.Event()
    failure = RuntimeError("producer died")
    second_batches: List[List[int]] = []

    def failing_produce(requests: Sequence[NumberRequest], _parameters: Any) -> List[int]:
        del requests
        is_computing.set()
        assert may_finish.wait(DiskCall.TIME_LIMIT_IN_SECONDS)
        raise failure

    def second_produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        second_batches.append([request.number for request in requests])
        for request in requests:
            yield request.number * 10

    first = DiskCall(tmp_path, number_step(failing_produce), [5])
    assert is_computing.wait(DiskCall.TIME_LIMIT_IN_SECONDS)

    second = DiskCall(tmp_path, number_step(second_produce), [5])
    second.join(DiskCall.WATCHED_IN_SECONDS)
    assert not second_batches, "the second caller computed beside the first"
    may_finish.set()

    assert first.results() is None and first.failure is failure
    assert second.results() == [50]
    assert second_batches == [[5]]


def test_a_process_killed_while_computing_releases_its_lock(tmp_path: pathlib.Path) -> None:
    """Catches a lock that another process does not observe or that outlives a killed process."""
    is_computing = multiprocessing.Event()
    process = multiprocessing.Process(target=_hold_until_killed, args=(tmp_path, is_computing), daemon=True)
    process.start()
    assert is_computing.wait(DiskCall.TIME_LIMIT_IN_SECONDS)

    batches: List[List[int]] = []

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        batches.append([request.number for request in requests])
        for request in requests:
            yield request.number * 10

    call = DiskCall(tmp_path, number_step(produce), [5])
    call.join(DiskCall.WATCHED_IN_SECONDS)
    assert not batches, "the entry was computed beside the other process"
    process.kill()
    process.join(DiskCall.TIME_LIMIT_IN_SECONDS)

    assert call.results() == [50]
    assert batches == [[5]]


def test_a_terminated_process_cleans_up_its_producer_working_directory(tmp_path: pathlib.Path) -> None:
    """Catches a SIGTERM killing a producer without running its cleanup ``finally`` block."""
    process = multiprocessing.get_context("spawn").Process(target=_compute_with_tempdir_until_terminated, args=(tmp_path,))
    process.start()
    give_up = time.monotonic() + DiskCall.TIME_LIMIT_IN_SECONDS
    while not list(tmp_path.glob("work_*/begun")) and time.monotonic() < give_up:
        time.sleep(0.01)
    assert list(tmp_path.glob("work_*/begun")), "the producer never began"
    process.terminate()
    process.join(DiskCall.TIME_LIMIT_IN_SECONDS)

    assert process.exitcode == 143
    assert not list(tmp_path.glob("work_*"))


def test_leaving_on_termination_restores_the_callers_signal_handler() -> None:
    """Catches a SIGTERM handler left behind after the block or overwriting a non-default handler."""
    before = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with PreparedDiskCache.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL

        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with PreparedDiskCache.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, before)


def test_only_a_batch_with_a_miss_takes_locks_one_per_missing_entry(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a lock taken on a warm hit, which would serialise warm runs behind cold ones."""
    import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows

    locked: List[str] = []
    monkeypatch.setattr(fcntl, "flock", lambda lock_file, operation: locked.append(os.path.relpath(lock_file.name, tmp_path)))
    step = number_step(lambda reqs, _p: [r.number * 10 for r in reqs])

    PreparedDiskCache.resolve(step, [NumberRequest(5), NumberRequest(5)], None, cache_locations=str(tmp_path))
    PreparedDiskCache.resolve(step, [NumberRequest(5)], None, cache_locations=str(tmp_path))
    expected_lock = os.path.join("locks", f"{step.kind.value}_{step.key_of(NumberRequest(5))}.lock")
    assert locked == [expected_lock]
    PreparedDiskCache.resolve(step, [NumberRequest(5), NumberRequest(3)], None, cache_locations=str(tmp_path))
    assert len(locked) == 2


def test_lock_files_are_empty_and_windows_without_fcntl_creates_none(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches lock files holding bytes, lying beside entries, or failing when ``fcntl`` is absent."""
    names = ["weather_series_aaa", "pv_series_bbb"]
    with PreparedDiskCache.exclusive_access_to(names, str(tmp_path / "linux")):
        lock_files = [path for path in (tmp_path / "linux").rglob("*") if path.is_file()]
    assert {path.name for path in lock_files} == {f"{name}.lock" for name in names}
    assert all(path.parent == tmp_path / "linux" / "locks" and path.stat().st_size == 0 for path in lock_files)

    monkeypatch.setitem(sys.modules, "fcntl", None)
    with PreparedDiskCache.exclusive_access_to(names, str(tmp_path / "windows")):
        assert not (tmp_path / "windows").exists()


def test_each_result_is_saved_and_counted_immediately_and_failed_requests_are_not_saved(tmp_path: pathlib.Path) -> None:
    """Catches results buffered until the end of a batch, or a FailedRequest cached or counted."""
    saved_before_next: List[Tuple[int, List[int]]] = []
    counted: List[int] = []

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[Union[CountedResult, FailedRequest]]:
        for request in requests:
            saved_before_next.append((request.number, list(counted)))
            if request.number == 7:
                yield FailedRequest("seven failed")
            else:
                yield CountedResult(result=request.number * 10, on_saved=lambda _dir, num=request.number: counted.append(num))

    step = number_step(produce)
    first = PreparedDiskCache.resolve(step, [NumberRequest(5), NumberRequest(7), NumberRequest(9)], None, cache_locations=str(tmp_path))

    assert first == [50, FailedRequest("seven failed"), 90]
    assert saved_before_next == [(5, []), (7, [5]), (9, [5])]
    assert counted == [5, 9]
    assert PreparedDiskCache.lookup(step.cache_key_of(NumberRequest(5)), str(tmp_path)).exists
    assert not PreparedDiskCache.lookup(step.cache_key_of(NumberRequest(7)), str(tmp_path)).exists
    assert PreparedDiskCache.lookup(step.cache_key_of(NumberRequest(9)), str(tmp_path)).exists
